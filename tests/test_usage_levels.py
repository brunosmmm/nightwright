"""SPEC-0893: the usage levels Claude runs report."""
import base64
import datetime as dt
import gzip
import json
import socket
import subprocess
import threading
import types
from zoneinfo import ZoneInfo

import pytest
from test_agentic_e2e import make_cfg, run_cli

from nightwright.agentic import queue as Q
from nightwright.agentic import remote_personas as RPS
from nightwright.agentic import runner as R
from nightwright.agentic import store as S
from nightwright.agentic import usage_levels as UV

pytestmark = pytest.mark.fast

TZ = ZoneInfo("America/New_York")


def at(hour, minute=0, day=29, month=12, year=2026):
    return dt.datetime(year, month, day, hour, minute, tzinfo=TZ).timestamp()


def when(epoch):
    return dt.datetime.fromtimestamp(epoch, TZ)


NOW = at(1, 30)
RESET5 = at(2, 20)
RESET7 = at(21, 0, day=3, month=1, year=2027)


@pytest.fixture
def cfg(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs" / "specs").mkdir(parents=True)
    script = tmp_path / "script.json"
    script.write_text("[]", encoding="utf-8")
    return make_cfg(tmp_path, repo, script)


def event(t, five=None, seven=None, *, reset5=RESET5, reset7=RESET7, overage="rejected"):
    """A real `rate_limit_event` line, session and uuid removed."""
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five, "resetsAt": reset5, "status": "allowed"}
    if seven is not None:
        windows["seven_day"] = {"utilization": seven, "resetsAt": reset7, "status": "allowed"}
    row = {"type": "rate_limit_event",
           "rate_limit_info": {"status": "allowed", "resetsAt": reset5,
                               "rateLimitType": "five_hour", "overageStatus": overage,
                               "overageDisabledReason": "org_level_disabled",
                               "isUsingOverage": False, "unifiedWindows": windows}}
    if t is not None:
        row["written_at"] = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z")
    return json.dumps(row) + "\n"


def run_dir(tmp_path, *lines, name="001-implementer", backend="claude"):
    d = tmp_path / "runs" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "request.json").write_text(json.dumps({"backend": backend}), encoding="utf-8")
    (d / "stream.jsonl").write_text("".join(lines), encoding="utf-8")
    return d


def note(cfg, tmp_path, *lines, **kw):
    UV.note_run(cfg, run_dir(tmp_path, *lines, **kw))


def levels(cfg):
    return UV.load(cfg)["levels"]


def entries(cfg, now=NOW):
    return {e["window"]: e for e in UV.view(cfg, when(now))}


def journal_kinds(cfg):
    return [r["kind"] for r in Q.read_journal(cfg)]


# ---- parsing ----------------------------------------------------------------------------------

def test_both_windows_are_kept_newest_wins_and_bad_lines_are_skipped(cfg, tmp_path, monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("no subprocess or request is made")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket, "socket", refuse)
    note(cfg, tmp_path, "not json rate_limit_event\n",
         json.dumps({"type": "assistant", "text": '"rate_limit_event"'}) + "\n",
         '{"type":"rate_limit_event","rate_limit_info":null}\n',
         '{"type":"rate_limit_event","rate_limit_info":{"unifiedWindows":{"five_hour":'
         '{"utilization":"high","resetsAt":1}}}}\n',
         '["rate_limit_event"]\n',
         event(at(1, 0), 0.57, 0.38), event(at(1, 10), 0.58, 0.39))
    note(cfg, tmp_path, event(at(0, 50), 0.11, 0.12), name="002-older")
    got = levels(cfg)
    assert (got["claude:five_hour"]["percent"], got["claude:five_hour"]["reset_at"]) == (58, RESET5)
    assert (got["claude:seven_day"]["percent"], got["claude:seven_day"]["reset_at"]) == (39, RESET7)
    assert got["claude:five_hour"]["reported_at"] == at(1, 10)
    assert got["claude:five_hour"]["first_at"] == at(0, 50)
    assert [p for _, p in got["claude:five_hour"]["points"]] == [11, 57, 58]
    assert json.loads(UV.levels_path(cfg).read_text())["schema"] == "nw.usage.v1"
    assert "usage_levels_failed" not in journal_kinds(cfg)


def test_top_level_fallback_rejected_overage_and_mtime(cfg):
    def parse(info, mtime=7.0):
        return UV.parse_line(json.dumps(
            {"type": "rate_limit_event", "rate_limit_info": info}).encode(), mtime)

    top = {"utilization": 0.35, "resetsAt": RESET7, "rateLimitType": "seven_day"}
    [got] = parse(top)
    assert (got["window"], got["percent"], got["at"], got["overage"]) == ("seven_day", 35, 7.0, False)
    assert parse({**top, "status": "rejected", "utilization": None})[0]["percent"] == 100
    assert parse({**top, "isUsingOverage": True})[0]["overage"] is True
    assert parse({**top, "overageStatus": "allowed_warning"})[0]["overage"] is True
    assert parse({**top, "rateLimitType": "seven_day_opus"}) == []
    for bad in ({"utilization": True}, {"utilization": -0.1}, {"utilization": None},
                {"resetsAt": None}, {"resetsAt": 0}, {"resetsAt": 1e20}):
        assert parse({**top, **bad}) == [], bad
    assert UV.parse_line(b"", 0.0) == []


def test_a_new_reset_time_starts_a_new_window_and_an_older_one_is_ignored(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0), 0.90), event(at(2, 30), 0.02, reset5=at(7, 20)))
    note(cfg, tmp_path, event(at(1, 10), 0.95), name="002-late")
    got = levels(cfg)["claude:five_hour"]
    assert (got["percent"], got["reset_at"], got["first_at"]) == (2, at(7, 20), at(2, 30))
    assert got["points"] == [[at(2, 30), 2]]


# ---- a window a later report no longer names (SPEC-0911) ---------------------------------------

def test_a_window_no_longer_named_is_not_current(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0), 0.97, 0.50), event(at(1, 10), None, 0.0))
    assert list(entries(cfg)) == ["seven_day"]
    note(cfg, tmp_path, event(at(1, 5), 0.97, 0.50), name="002-late")           # read late
    note(cfg, tmp_path, event(at(1, 6), 0.98, reset5=at(3, 0)), name="003-late")
    assert list(entries(cfg)) == ["seven_day"]


def test_a_window_named_again_starts_anew(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0), 0.97, 0.50), event(at(1, 10), None, 0.0),
         event(at(1, 20), 0.03, 0.01))
    rec = levels(cfg)["claude:five_hour"]
    assert (rec["percent"], rec["first_at"], rec["points"]) == (3.0, at(1, 20), [[at(1, 20), 3.0]])
    assert entries(cfg)["five_hour"]["percent"] == 3.0


def test_an_older_report_without_the_window_changes_nothing(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0), 0.40, 0.50))
    note(cfg, tmp_path, event(at(0, 50), None, 0.49), name="002-late")
    note(cfg, tmp_path, event(at(1, 10)), name="003-names-none")
    assert set(entries(cfg)) == {"five_hour", "seven_day"}


def test_a_report_of_one_limit_only_says_nothing_about_the_other(cfg, tmp_path):
    row = {"type": "rate_limit_event", "written_at": "2026-12-29T06:10:00.000Z",
           "rate_limit_info": {"status": "allowed", "resetsAt": RESET7, "utilization": 0.5,
                               "rateLimitType": "seven_day"}}
    note(cfg, tmp_path, event(at(1, 0), 0.40, 0.50), json.dumps(row) + "\n")
    assert set(entries(cfg)) == {"five_hour", "seven_day"}


def test_points_older_than_a_day_are_dropped(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0, day=27), seven=0.1), event(at(1, 0), seven=0.2))
    assert levels(cfg)["claude:seven_day"]["points"] == [[at(1, 0), 20]]


# ---- following and feeding --------------------------------------------------------------------

def test_follow_takes_only_new_complete_lines(cfg, tmp_path):
    second = event(at(1, 10), 0.20)
    d = run_dir(tmp_path, event(at(1, 0), 0.15), second[:40])
    UV.follow(cfg, [d])
    assert levels(cfg)["claude:five_hour"]["percent"] == 15
    first = len(event(at(1, 0), 0.15))
    assert UV.load(cfg)["offsets"] == {str(d): first}
    # the bytes already read are not read again: a changed first line has no effect
    (d / "stream.jsonl").write_text(event(at(1, 20), 0.99) + second, encoding="utf-8")
    UV.follow(cfg, [d])
    assert levels(cfg)["claude:five_hour"]["percent"] == 20
    assert UV.load(cfg)["offsets"] == {str(d): first + len(second)}
    # a shorter (rewritten) stream is read from its start
    (d / "stream.jsonl").write_text(event(at(1, 30), 0.30), encoding="utf-8")
    UV.follow(cfg, [d])
    assert levels(cfg)["claude:five_hour"]["percent"] == 30
    UV.follow(cfg, [])
    assert UV.load(cfg)["offsets"] == {}


def test_nothing_to_read_writes_nothing_and_a_failure_is_journalled(cfg, tmp_path, monkeypatch):
    UV.follow(cfg, [])
    UV.follow(cfg, [tmp_path / "no-such-run"])
    UV.note_run(cfg, tmp_path / "no-such-run")
    assert not UV.levels_path(cfg).exists()
    assert "usage_levels_failed" not in journal_kinds(cfg)

    broken = run_dir(tmp_path, name="002-broken")
    (broken / "stream.jsonl").unlink()
    (broken / "stream.jsonl").mkdir()
    good = run_dir(tmp_path, event(at(1, 0), 0.10))
    UV.follow(cfg, [broken, good])                      # one bad stream stops no other
    assert levels(cfg)["claude:five_hour"]["percent"] == 10
    assert journal_kinds(cfg).count("usage_levels_failed") == 1

    def boom(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(UV, "_atomic_write", boom)
    UV.note_run(cfg, run_dir(tmp_path, event(at(1, 5), 0.20), name="003-x"))
    UV.follow(cfg, [run_dir(tmp_path, event(at(1, 6), 0.30), name="004-x")])
    assert journal_kinds(cfg).count("usage_levels_failed") == 3


def test_an_unreadable_levels_file_and_bad_records_show_nothing(cfg):
    UV.levels_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    for text in ("{", "[1]", json.dumps({"levels": {"claude:five_hour": {"percent": "x"},
                                                    "claude:monthly": {}, "five_hour": 1}})):
        UV.levels_path(cfg).write_text(text, encoding="utf-8")
        assert UV.view(cfg, when(NOW)) == []


def test_a_number_no_date_can_be_made_of_is_skipped(cfg):
    UV.levels_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    UV.levels_path(cfg).write_text(json.dumps({"levels": {"claude:five_hour": {
        "percent": 1, "reset_at": 1e20, "reported_at": 0, "first_at": 0}}}), encoding="utf-8")
    assert UV.records(cfg) == [] and UV.view(cfg, when(NOW)) == []


def test_the_last_line_of_a_finished_stream_needs_no_newline(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0), 0.10), event(at(1, 5), 0.20).rstrip("\n"))
    assert levels(cfg)["claude:five_hour"]["percent"] == 20


def test_a_stream_read_twice_and_two_reports_in_one_minute(cfg, tmp_path):
    d = run_dir(tmp_path, event(at(1, 0), 0.10), event(at(1, 0) + 30, 0.12))
    UV.follow(cfg, [d])
    once = levels(cfg)
    UV.note_run(cfg, d)
    assert levels(cfg) == once
    assert once["claude:five_hour"]["points"] == [[at(1, 0) + 30, 12]]


def test_the_backend_of_a_run_and_a_bad_stored_offset(cfg, tmp_path):
    for i, (request, backend) in enumerate((('{"runner": "cursor"}', "cursor"),
                                            ('{"pi_provider": "x"}', "pi"),
                                            ("[", "claude"), (None, "claude"))):
        d = run_dir(tmp_path, event(at(1, i), 0.10), name=f"{i:03d}-x")
        if request is None:
            (d / "request.json").unlink()
        else:
            (d / "request.json").write_text(request, encoding="utf-8")
        UV.levels_path(cfg).parent.mkdir(parents=True, exist_ok=True)
        UV.levels_path(cfg).write_text(json.dumps({"offsets": {str(d): "far"}}),
                                       encoding="utf-8")
        UV.follow(cfg, [d])
        assert list(levels(cfg)) == [f"{backend}:five_hour"], request
    assert UV.parse_line(event(None, 0.1).replace('"type"', '"written_at": "soon", "type"', 1)
                         .encode(), 5.0)[0]["at"] == 5.0


def test_a_stale_run_closed_by_the_queue_is_collected_with_the_config(cfg, monkeypatch):
    seen = []

    class Stop(Exception):
        pass

    def collect(req, c=None):
        seen.append(c)
        raise Stop

    monkeypatch.setattr(R, "collect", collect)
    monkeypatch.setattr(Q.RP, "run_status", lambda rd: "finished")
    with pytest.raises(Stop):
        Q._close_stale(cfg, "c1", {"run_id": "001-implementer", "persona": "implementer"},
                       Q._Ctx(cfg))
    assert seen == [cfg]


def test_concurrent_notes_lose_no_backend(cfg, tmp_path):
    dirs = [run_dir(tmp_path, event(at(1, 0), 0.10), name=f"{i:03d}-x", backend=f"b{i}")
            for i in range(8)]
    threads = [threading.Thread(target=UV.note_run, args=(cfg, d)) for d in dirs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(levels(cfg)) == {f"b{i}:five_hour" for i in range(8)}


def _request(run):
    return R.rebuild_request(run)


def test_a_finished_local_run_is_read_when_collected(cfg, tmp_path):
    d = run_dir(tmp_path / "c1", event(at(1, 0), 0.42))
    R.collect(_request(d), cfg)
    assert levels(cfg)["claude:five_hour"]["percent"] == 42


def test_the_selected_runner_collects_with_the_config(cfg, tmp_path, monkeypatch):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    for kind in ("claude", "cursor", "pi"):
        assert R.select_runner(cfg, runner=kind).cfg is cfg
    with pytest.raises(ValueError, match="unknown agentic.runner"):
        R.select_runner(cfg, runner="other")
    d = run_dir(tmp_path / "c1", event(at(1, 0), 0.43))
    monkeypatch.setattr(R.RP, "run_status", lambda rd: "finished")
    (d / "proc.json").write_text("{}", encoding="utf-8")
    R.select_runner(cfg, runner="claude").run(_request(d))
    assert levels(cfg)["claude:five_hour"]["percent"] == 43


def test_the_tick_follows_the_live_persona_runs(cfg):
    from concurrent.futures import Future
    d = S.runs_dir(cfg, "SPEC-0001-x") / "001-implementer"
    d.mkdir(parents=True)
    (d / "stream.jsonl").write_text(event(at(1, 0), 0.44), encoding="utf-8")
    pool = Q.StepPool()
    pool.adopted = True
    state = {"id": "SPEC-0001-x", "state": "IMPLEMENTING"}
    pool.flights["SPEC-0001-x"] = Q._Flight(
        state, None, tasks=[(Q.Step("implement"), Future(), None)],
        runs=[("001-implementer", 60)])
    Q.tick(cfg, pool=pool, admit=False)
    assert levels(cfg)["claude:five_hour"]["percent"] == 44
    with open(d / "stream.jsonl", "a", encoding="utf-8") as f:
        f.write(event(at(1, 10), 0.45))
    Q.tick(cfg, pool=pool, admit=False)
    assert levels(cfg)["claude:five_hour"]["percent"] == 45


# ---- remote runs ------------------------------------------------------------------------------

def _remote(cfg):
    return types.SimpleNamespace(cfg=cfg, worker={"name": "w1"}, state={"id": "c1", "repo": {}})


def test_a_finished_remote_run_is_read_from_the_done_frame(cfg, tmp_path):
    d = tmp_path / "c1" / "runs" / "001-implementer"
    files = {name: base64.b64encode(gzip.compress(text.encode())).decode() for name, text in
             (("stream.jsonl", event(at(1, 0), 0.61, 0.22)),
              ("request.json", json.dumps({"backend": "claude"})))}
    req = R.RunRequest(persona="implementer", prompt="", system_append="", cwd=tmp_path,
                       model="m", effort=None, max_budget_usd=1.0, timeout_s=60,
                       permission_mode="", read_only=True, allowed_tools=(), add_dirs=(),
                       json_schema={}, env={}, run_dir=d)
    RPS._finish(_remote(cfg), req, None, {"job_id": "j1", "read_only": True},
                {"files": files, "result": {"exit_code": 0, "is_error": False}})
    got = levels(cfg)
    assert got["claude:five_hour"]["percent"] == 61
    assert got["claude:seven_day"]["percent"] == 22


def test_an_applied_remote_run_is_read_from_its_files(cfg, tmp_path):
    d = run_dir(tmp_path / "c1", event(at(1, 0), 0.62))
    RPS._applied(_remote(cfg), _request(d), None, "j1")
    assert levels(cfg)["claude:five_hour"]["percent"] == 62


# ---- the words --------------------------------------------------------------------------------

def test_level_words_age_and_expiry(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 30), 0.35, 0.40))
    got = UV.view(cfg, when(NOW))
    assert [e["window"] for e in got] == ["five_hour", "seven_day"]
    assert got[0]["text"] == "Claude 35 percent of the 5-hour limit, resets 2:20 am"
    assert got[1]["text"] == "Claude 40 percent of the weekly limit, resets Jan 3, 9:00 pm"
    assert got[0]["short"] == "35% of 5-hour, resets 2:20 am" and got[1]["short"] == "week 40%"
    assert got[0]["reset_at"] == "2026-12-29T02:20:00-05:00"
    assert (got[0]["pace"], got[0]["advice"], got[0]["reached_at"], got[0]["as_of"]) \
        == (None, None, None, None)
    assert entries(cfg, at(2, 30) - 1800)["seven_day"]["as_of"] is None
    assert set(entries(cfg, RESET5)) == {"seven_day"}       # past its reset
    assert UV.view(cfg, when(RESET7)) == []


def test_a_report_older_than_an_hour_says_as_of(cfg, tmp_path):
    note(cfg, tmp_path, event(at(0, 29), 0.35))
    assert entries(cfg, at(1, 29))["five_hour"]["as_of"] is None
    old = entries(cfg)["five_hour"]
    assert old["text"].endswith("resets 2:20 am, as of 12:29 am")
    assert old["as_of"] == "as of 12:29 am"
    note(cfg, tmp_path, event(at(23, 0, day=28), seven=0.40), name="002-x")
    assert entries(cfg)["seven_day"]["as_of"] == "as of Dec 28, 11:00 pm"


def _pace(cfg, tmp_path, first, last, *, reset5=RESET5, t0=at(1, 10), t1=NOW, **kw):
    note(cfg, tmp_path, event(t0, first, reset5=reset5, **kw),
         event(t1, last, reset5=reset5, **kw))
    return entries(cfg, t1)["five_hour"]


ADVICE = ("More slots would not get more done: at this pace the 5-hour limit is reached "
          "before it resets.")


@pytest.mark.parametrize("reset5, pace, advice", [
    (at(3, 20), "At this pace reached at 3:10 am", ADVICE),
    (at(3, 19), "At this pace reached at 3:10 am", None),
    (at(3, 10), "At this pace not reached before the reset", None),
    (at(2, 20), "At this pace not reached before the reset", None),
])
def test_advice_needs_ten_minutes_of_lead(cfg, tmp_path, reset5, pace, advice):
    got = _pace(cfg, tmp_path, 0.40, 0.50, reset5=reset5)
    assert (got["pace"], got["advice"]) == (pace, advice)
    assert got["reached_at"] == (None if "not reached" in pace else "2026-12-29T03:10:00-05:00")


def test_no_advice_with_overage_allowed(cfg, tmp_path):
    got = _pace(cfg, tmp_path, 0.40, 0.50, reset5=at(5, 0), overage="allowed")
    assert got["pace"] == "At this pace reached at 3:10 am" and got["advice"] is None


@pytest.mark.parametrize("t0, first, last", [
    (at(1, 21), 0.40, 0.50),        # 9 minutes
    (at(1, 10), 0.50, 0.50),        # no rise
    (at(1, 10), 0.60, 0.50),        # falling
    (at(0, 59), 0.40, 0.50),        # the first point is over 30 minutes old: one point left
])
def test_no_pace_with_too_few_points(cfg, tmp_path, t0, first, last):
    got = _pace(cfg, tmp_path, first, last, t0=t0, reset5=at(5, 0))
    assert (got["pace"], got["advice"]) == (None, None)


def test_a_pace_from_ten_minutes_of_points_and_limit_reached(cfg, tmp_path):
    assert _pace(cfg, tmp_path, 0.40, 0.50, t0=at(1, 20))["pace"].startswith("At this pace")
    note(cfg, tmp_path, event(at(1, 31), 1.0), name="002-x")
    got = entries(cfg, at(1, 31))["five_hour"]
    assert (got["pace"], got["advice"]) == ("Limit reached", None)


def test_the_weekly_pace_needs_two_hours(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0), seven=0.40), event(at(2, 59), seven=0.45))
    assert entries(cfg, at(3, 0))["seven_day"]["pace"] is None
    note(cfg, tmp_path, event(at(3, 0), seven=0.50), name="002-x")
    got = entries(cfg, at(3, 0))["seven_day"]               # 10 percent in 2 hours
    assert got["pace"] == "At this pace reached at 1:00 pm"      # today: the time alone
    assert got["advice"] == ("More slots would not get more done: at this pace the weekly "
                             "limit is reached before it resets.")


def test_a_weekly_reach_on_another_day_says_the_date(cfg, tmp_path):
    note(cfg, tmp_path, event(at(1, 0), seven=0.40), event(at(3, 0), seven=0.42))
    assert entries(cfg, at(3, 0))["seven_day"]["pace"] == \
        "At this pace reached at Dec 31, 1:00 pm"


# ---- the queue list and the signature ---------------------------------------------------------

def _note_now(cfg, tmp_path, age_s=0, **kw):
    now = dt.datetime.now().timestamp()
    note(cfg, tmp_path, event(now - age_s, 0.35, reset5=now + 3600, reset7=now - 1), **kw)
    return now


def test_queue_list_prints_the_lines_and_json_carries_usage(cfg, tmp_path, monkeypatch):
    def listing(*args):
        r = run_cli(cfg, monkeypatch, ["queue", "list", *args])
        assert r.exit_code == 0, r.output
        return r.output

    assert json.loads(listing("--json"))["usage"] == []     # no report: no entry, no line
    assert "percent of the" not in listing()
    _note_now(cfg, tmp_path, age_s=3700)
    out = listing()
    assert "Claude 35 percent of the 5-hour limit, resets" in out and ", as of" in out
    assert "weekly limit" not in out                        # past its reset
    [got] = json.loads(listing("--json"))["usage"]
    assert {"backend", "window", "percent", "reset_at", "reported_at", "reached_at", "text",
            "pace", "advice"} <= set(got)
    assert (got["backend"], got["window"], got["percent"]) == ("claude", "five_hour", 35)


def test_queue_list_prints_the_pace_and_advice_lines(cfg, tmp_path, monkeypatch):
    now = dt.datetime.now().timestamp()
    note(cfg, tmp_path, event(now - 1200, 0.40, reset5=now + 4 * 3600),
         event(now, 0.60, reset5=now + 4 * 3600))
    out = run_cli(cfg, monkeypatch, ["queue", "status"]).output
    assert "At this pace reached at" in out and "More slots would not get more done" in out


def test_a_failing_view_never_fails_the_queue_list(cfg, monkeypatch):
    def boom(*a, **kw):
        raise TypeError("bad record")
    monkeypatch.setattr(UV, "view", boom)
    r = run_cli(cfg, monkeypatch, ["queue", "list", "--json"])
    assert r.exit_code == 0 and json.loads(r.output)["usage"] == []
    assert "usage_levels_failed" in journal_kinds(cfg)


def test_the_signature_moves_with_the_file_age_and_reset(cfg, tmp_path):
    assert UV.signature(cfg) == ()
    note(cfg, tmp_path, event(at(1, 0), 0.10))
    first = UV.signature(cfg, when(NOW))
    assert UV.signature(cfg, when(NOW + 60)) == first
    assert UV.signature(cfg, when(at(2, 1))) != first       # grown old
    assert UV.signature(cfg, when(RESET5)) != first         # the reset passed
    note(cfg, tmp_path, event(at(1, 10), 0.11), name="002-x")
    assert UV.signature(cfg, when(NOW)) != first


# ---- SPEC-0899: the levels Cursor and Pi report -----------------------------------------------

def limits(backend, t=None, **body):
    """A `provider_limits` line as the wrappers write it."""
    written = dt.datetime.fromtimestamp(t if t is not None else at(1, 25),
                                        dt.timezone.utc).isoformat()
    return json.dumps({"type": "provider_limits", "backend": backend, "written_at": written,
                       **body}) + "\n"


def claude_headers(five=None, **extra):
    headers = {f"anthropic-ratelimit-unified-{k}": v for k, v in extra.items()}
    if five is not None:
        headers["anthropic-ratelimit-unified-5h-utilization"] = str(five)
        headers["anthropic-ratelimit-unified-5h-reset"] = str(int(RESET5))
    return headers


def codex(slot="primary", percent=None, minutes=None, reset=None, after=None):
    got = {"used_percent": percent, "window_minutes": minutes, "reset_at": reset,
           "reset_after_seconds": after}
    return {slot: {k: v for k, v in got.items() if v is not None}}


def by_key(cfg, now=NOW):
    return {f"{e['backend']}:{e['window']}": e for e in UV.view(cfg, when(now))}


def test_pi_claude_headers_are_kept_apart_from_claude(cfg, tmp_path, monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("no subprocess or request is made")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket, "socket", refuse)
    headers = claude_headers("0.42", **{"7d-utilization": "0.1", "7d-reset": str(int(RESET7))})
    note(cfg, tmp_path, event(at(1, 0), 0.57), limits("pi", headers=headers), backend="claude")
    got = levels(cfg)
    assert sorted(got) == ["claude:five_hour", "pi/claude:five_hour", "pi/claude:seven_day"]
    assert got["claude:five_hour"]["percent"] == 57
    assert (got["pi/claude:five_hour"]["percent"], got["pi/claude:five_hour"]["reset_at"]) \
        == (42, RESET5)
    assert (got["pi/claude:seven_day"]["percent"], got["pi/claude:seven_day"]["reset_at"]) \
        == (10, RESET7)


def test_codex_headers_and_event_give_pi_chatgpt_levels(cfg, tmp_path):
    headers = {"x-codex-primary-used-percent": "40", "x-codex-primary-window-minutes": "300",
               "x-codex-primary-reset-at": str(int(RESET5))}
    note(cfg, tmp_path, limits("pi", headers=headers), backend="pi")
    note(cfg, tmp_path, limits("pi", event=codex("secondary", 7.5, 10080, RESET7)),
         name="002-event", backend="pi")
    got = levels(cfg)
    assert sorted(got) == ["pi/chatgpt:five_hour", "pi/chatgpt:seven_day"]
    assert (got["pi/chatgpt:five_hour"]["percent"], got["pi/chatgpt:five_hour"]["reset_at"]) \
        == (40, RESET5)
    assert got["pi/chatgpt:seven_day"]["percent"] == 7.5


@pytest.mark.parametrize("minutes, window, limit", [
    (120, "120m", "2-hour limit"), (90, "90m", "90-minute limit"),
    (None, "primary", "primary limit"), (0, "primary", "primary limit")])
def test_a_window_from_its_minutes(cfg, tmp_path, minutes, window, limit):
    note(cfg, tmp_path, limits("pi", event=codex("primary", 40, minutes, RESET5)))
    assert by_key(cfg)[f"pi/chatgpt:{window}"]["text"].startswith(
        f"Pi (ChatGPT) 40 percent of the {limit}, resets ")


@pytest.mark.parametrize("error, percent, reset", [
    ({"limit": "200", "remaining": "50", "reset": str(int(RESET5))}, 75, RESET5),
    ({"limit": 200, "remaining": 0}, 100, None),
    ({"reset": int(RESET5)}, None, RESET5),
    ({"retry_after": "3600s"}, None, at(1, 25) + 3600),
    ({"retry_after": "3600"}, None, at(1, 25) + 3600),
    ({"limit": 100, "reset": int(RESET5)}, None, RESET5),
    ({"remaining": 3, "retry_after": "600s"}, None, at(1, 25) + 600),
])
def test_cursor_error_data_keeps_what_it_has(cfg, tmp_path, error, percent, reset):
    note(cfg, tmp_path, limits("cursor", error=error), backend="cursor")
    got = levels(cfg)["cursor:rate_limit"]
    assert (got["percent"], got["reset_at"]) == (percent, reset)


@pytest.mark.parametrize("line", [
    limits("cursor", error={}),
    limits("cursor", error={"limit": 100}),
    limits("cursor", error={"limit": 0, "remaining": 0}),
    limits("cursor", error={"limit": 5, "remaining": 0, "retry_after": "60s"}),   # per minute
    limits("cursor", error={"reset": int(at(1, 25)) + 299}),
    limits("cursor", error="nope"),
    limits("cursor", error={"limit": 5, "remaining": 9}),
    limits("pi", headers={"x-ratelimit-limit-requests": "10", "x-ratelimit-remaining-requests":
                          "0", "x-ratelimit-reset-requests": "60", "retry-after": "3600"}),
    limits("pi", headers={"x-codex-primary-used-percent": "nan"}),
    limits("pi", headers={"anthropic-ratelimit-unified-5h-utilization": "-1"}),
    limits("pi", event={"primary": None}),
    limits("pi"),
    limits("other", headers=claude_headers("0.5")),
    '{"type":"provider_limits","backend":"pi"\n',
])
def test_reports_that_give_no_level(cfg, tmp_path, line):
    note(cfg, tmp_path, line)
    assert levels(cfg) == {}


def test_a_computed_reset_near_the_stored_one_is_the_same_window(cfg, tmp_path):
    for i, (t, after) in enumerate([(at(1, 0), 3600), (at(1, 10), 3000 + 120)]):
        note(cfg, tmp_path, limits("pi", t, event=codex("primary", 40 + i, 300, after=after)),
             name=f"{i}")
    got = levels(cfg)["pi/chatgpt:five_hour"]
    assert (got["reset_at"], got["first_at"], got["percent"]) == (at(2, 0), at(1, 0), 41)
    note(cfg, tmp_path, limits("pi", at(1, 20), event=codex("primary", 1, 300, after=2521)),
         name="2")
    got = levels(cfg)["pi/chatgpt:five_hour"]                  # 121 s later: a new window
    assert (got["reset_at"], got["first_at"]) == (at(1, 20) + 2521, at(1, 20))


def test_order_and_labels(cfg, tmp_path):
    both = {**codex("primary", 1, None, RESET5), **codex("secondary", 2, 10080, RESET7)}
    note(cfg, tmp_path, limits("pi", headers=claude_headers("0.3")),
         limits("pi", event=both), limits("pi", event=codex("secondary", 3, 300, RESET5)),
         limits("cursor", error={"reset": int(RESET5)}), event(at(1, 0), 0.5, 0.2))
    got = UV.view(cfg, when(NOW))
    assert [(e["backend"], e["window"], e["label"]) for e in got] == [
        ("claude", "five_hour", "Claude"), ("claude", "seven_day", "Claude"),
        ("cursor", "rate_limit", "Cursor"),
        ("pi/chatgpt", "five_hour", "Pi (ChatGPT)"),
        ("pi/chatgpt", "seven_day", "Pi (ChatGPT)"),
        ("pi/chatgpt", "primary", "Pi (ChatGPT)"),
        ("pi/claude", "five_hour", "Pi (Claude)")]


@pytest.mark.parametrize("minutes, percent, reset, text, short", [
    (300, 40, RESET5, "40 percent of the 5-hour limit, resets 2:20 am",
     "40% of 5-hour, resets 2:20 am"),
    (300, 40, None, "40 percent of the 5-hour limit", "40% of 5-hour"),
    (300, None, RESET5, "5-hour limit resets 2:20 am", "5-hour limit resets 2:20 am"),
    (10080, 40, RESET7, "40 percent of the weekly limit, resets Jan 3, 9:00 pm", "week 40%"),
    (10080, 40, None, "40 percent of the weekly limit", "week 40%"),
    (10080, None, RESET7, "weekly limit resets Jan 3, 9:00 pm",
     "weekly limit resets Jan 3, 9:00 pm"),
    (1440, 40, RESET5, "40 percent of the 24-hour limit, resets 2:20 am", "40% of 24-hour limit"),
    (1500, 40, RESET5, "40 percent of the 25-hour limit, resets Dec 29, 2:20 am",
     "40% of 25-hour limit"),
    (None, 40, RESET5, "40 percent of the primary limit, resets Dec 29, 2:20 am",
     "40% of primary limit"),
    (None, 40, None, "40 percent of the primary limit", "40% of primary limit"),
    (None, None, RESET5, "primary limit resets Dec 29, 2:20 am",
     "primary limit resets Dec 29, 2:20 am"),
])
def test_words_for_every_window_and_missing_field(cfg, tmp_path, minutes, percent, reset, text,
                                                  short):
    note(cfg, tmp_path, limits("pi", event=codex("primary", percent, minutes, reset)))
    [got] = UV.view(cfg, when(NOW))
    assert (got["text"], got["short"]) == (f"Pi (ChatGPT) {text}", short)
    assert (got["percent"], got["reset_at"] is None) == (percent, reset is None)
    assert got["pace"] is None and got["advice"] is None


def test_the_words_of_cursors_rate_limit_and_as_of(cfg, tmp_path):
    note(cfg, tmp_path, limits("cursor", at(0, 5), error={"reset": int(RESET5)}))
    [got] = UV.view(cfg, when(NOW))
    assert got["text"] == "Cursor rate limit resets Dec 29, 2:20 am, as of 12:05 am"
    assert got["short"] == "rate limit resets Dec 29, 2:20 am" and got["as_of"] == "as of 12:05 am"
    assert UV.view(cfg, when(RESET5)) == []                    # past its reset


def _rising(cfg, tmp_path, make, first=50, last=80):
    note(cfg, tmp_path, make(at(1, 10), first), make(NOW, last))


@pytest.mark.parametrize("make, key, advice", [
    (lambda t, p: limits("pi", t, event=codex("primary", p, 300, RESET5)),
     "pi/chatgpt:five_hour",
     "More Pi (ChatGPT) runs would not get more done: at this pace its 5-hour limit is reached "
     "before it resets."),
    (lambda t, p: limits("pi", t, headers=claude_headers(p / 100)), "pi/claude:five_hour",
     "More Pi (Claude) runs would not get more done: at this pace its 5-hour limit is reached "
     "before it resets."),
])
def test_a_pi_window_of_known_length_has_pace_and_advice_naming_it(cfg, tmp_path, make, key,
                                                                   advice):
    _rising(cfg, tmp_path, make)
    got = by_key(cfg)[key]
    assert got["pace"].startswith("At this pace reached at ") and got["advice"] == advice


@pytest.mark.parametrize("minutes, span_min, paced", [
    (120, 9, False), (120, 20, True),               # up to a day: the 5-hour settings
    (1440, 20, True),
    (1500, 20, False), (1500, 120, True),           # longer: the weekly settings
    (10080, 20, False), (10080, 119, False), (10080, 120, True),
])
def test_the_pace_settings_follow_the_windows_length(cfg, tmp_path, minutes, span_min, paced):
    for name, t, percent in (("a", NOW - span_min * 60, 50), ("b", NOW, 80)):
        note(cfg, tmp_path, limits("pi", t, event=codex("primary", percent, minutes, RESET7)),
             name=name)
    [got] = UV.view(cfg, when(NOW))
    if paced:
        assert got["pace"].startswith("At this pace reached at ")
        assert "at this pace its " in got["advice"]
    else:
        assert got["pace"] is None and got["advice"] is None


@pytest.mark.parametrize("make", [
    lambda t, p: limits("cursor", t, error={"limit": 100, "remaining": 100 - p,
                                            "reset": int(RESET5)}),
    lambda t, p: limits("pi", t, event=codex("primary", p, None, RESET5)),
    lambda t, p: limits("pi", t, event=codex("secondary", p, None, RESET5)),
    lambda t, p: limits("pi", t, event=codex("primary", p, 300)),
    lambda t, p: limits("pi", t, event=codex("primary", None, 300, RESET5)),
])
def test_no_pace_or_advice_without_percent_reset_or_length(cfg, tmp_path, make):
    _rising(cfg, tmp_path, make)
    [got] = UV.view(cfg, when(NOW))
    assert got["pace"] is None and got["advice"] is None


def test_limit_reached_without_a_length(cfg, tmp_path):
    note(cfg, tmp_path, limits("cursor", error={"limit": 10, "remaining": 0}))
    [got] = UV.view(cfg, when(NOW))
    assert (got["pace"], got["advice"]) == ("Limit reached", None)


def test_a_rejected_pi_claude_window_counts_as_full(cfg, tmp_path):
    note(cfg, tmp_path, limits("pi", headers=claude_headers(**{"5h-status": "rejected"})))
    [got] = UV.view(cfg, when(NOW))
    assert (got["percent"], got["pace"], got["reset_at"]) == (100, "Limit reached", None)


@pytest.mark.parametrize("overage, advised", [("allowed", False), ("allowed_warning", False),
                                              ("rejected", True)])
def test_pi_claude_overage_allowed_gets_no_advice(cfg, tmp_path, overage, advised):
    _rising(cfg, tmp_path, lambda t, p: limits(
        "pi", t, headers=claude_headers(p / 100, **{"overage-status": overage})))
    [got] = UV.view(cfg, when(NOW))
    assert got["pace"].startswith("At this pace reached") and bool(got["advice"]) is advised


def test_a_level_without_a_reset_is_shown_for_a_day_and_starts_again(cfg, tmp_path):
    def report(t, p, name):
        note(cfg, tmp_path, limits("pi", t, event=codex("primary", p, 300)), name=name)

    report(at(1, 0), 10, "a")
    report(at(2, 0), 20, "b")
    assert levels(cfg)["pi/chatgpt:five_hour"]["first_at"] == at(1, 0)
    last = at(2, 0)
    assert len(UV.view(cfg, when(last + 24 * 3600 - 1))) == 1
    assert len(UV.records(cfg, when(last + 24 * 3600 - 1))) == 1
    assert UV.view(cfg, when(last + 24 * 3600)) == []
    assert UV.records(cfg, when(last + 24 * 3600)) == []
    assert "pi/chatgpt:five_hour" in levels(cfg)               # still in the file
    report(last + 25 * 3600, 30, "c")
    got = levels(cfg)["pi/chatgpt:five_hour"]
    assert (got["first_at"], got["percent"]) == (last + 25 * 3600, 30)
    assert got["points"] == [[last + 25 * 3600, 30]]
    report(at(1, 30), 99, "d")                                 # an old run read late
    assert levels(cfg)["pi/chatgpt:five_hour"] == got


def test_an_older_report_read_later_leaves_the_first_report_of_a_level_without_a_reset(
        cfg, tmp_path):
    for name, t, percent in (("a", at(1, 0), 20), ("b", at(0, 30), 10)):
        note(cfg, tmp_path, limits("pi", t, event=codex("primary", percent, 300)), name=name)
    got = levels(cfg)["pi/chatgpt:five_hour"]
    assert (got["first_at"], got["reported_at"], got["percent"]) == (at(1, 0), at(1, 0), 20)
    [(_, _, rec)] = UV.records(cfg, when(NOW))
    assert rec["first_at"] == at(1, 0)


def test_codex_secondary_headers_with_a_reset_after_seconds(cfg, tmp_path):
    headers = {"x-codex-secondary-used-percent": "12", "x-codex-secondary-window-minutes": "10080",
               "x-codex-secondary-reset-after-seconds": "7200"}
    note(cfg, tmp_path, limits("pi", at(1, 0), headers=headers), backend="pi")
    got = levels(cfg)["pi/chatgpt:seven_day"]
    assert (got["percent"], got["reset_at"]) == (12, at(3, 0))


def test_a_cursor_reset_five_minutes_off_is_kept(cfg, tmp_path):
    note(cfg, tmp_path, limits("cursor", at(1, 25), error={"reset": int(at(1, 30))}))
    assert levels(cfg)["cursor:rate_limit"]["reset_at"] == at(1, 30)


def test_queue_list_prints_a_pi_level_after_claudes(cfg, tmp_path, monkeypatch):
    now = dt.datetime.now().timestamp()
    note(cfg, tmp_path, limits("pi", now, event=codex("primary", 40, 300, now + 3600)),
         event(now, 0.35, reset5=now + 3600))
    text = run_cli(cfg, monkeypatch, ["queue", "list"]).output
    assert 0 <= text.index("Claude 35 percent of the 5-hour limit") \
        < text.index("Pi (ChatGPT) 40 percent of the 5-hour limit")
    usage = json.loads(run_cli(cfg, monkeypatch, ["queue", "list", "--json"]).output)["usage"]
    assert [(e["backend"], e["label"], e["percent"]) for e in usage] == \
        [("claude", "Claude", 35), ("pi/chatgpt", "Pi (ChatGPT)", 40)]


def test_a_live_pi_run_is_followed(cfg, tmp_path):
    run = run_dir(tmp_path, limits("pi", event=codex("primary", 12, 300, RESET5)), backend="pi")
    UV.follow(cfg, [run])
    assert levels(cfg)["pi/chatgpt:five_hour"]["percent"] == 12
    with open(run / "stream.jsonl", "a", encoding="utf-8") as f:
        f.write(limits("pi", at(1, 28), event=codex("primary", 13, 300, RESET5)))
    UV.follow(cfg, [run])
    assert levels(cfg)["pi/chatgpt:five_hour"]["percent"] == 13


def test_a_record_with_neither_percent_nor_reset_is_skipped(cfg):
    base = {"status": None, "reported_at": NOW, "first_at": NOW, "points": []}
    UV.levels_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    UV.levels_path(cfg).write_text(json.dumps({"levels": {
        "cursor:rate_limit": {**base, "percent": None, "reset_at": None},
        "pi/chatgpt:primary": {**base, "percent": 5},                  # no `reset_at` key
        "pi/chatgpt:0m": {**base, "percent": 5, "reset_at": None},     # no such window
        "pi/claude:five_hour": {**base, "percent": 5, "reset_at": None}}}), encoding="utf-8")
    assert [(b, w) for b, w, _ in UV.records(cfg, when(NOW))] == [("pi/claude", "five_hour")]


def test_the_first_percent_of_a_window_and_the_forecasts_keys_survive_a_report(cfg, tmp_path):
    """SPEC-0900"""
    note(cfg, tmp_path, event(at(1, 0), five=0.40))
    note(cfg, tmp_path, event(at(0, 30), five=0.20), name="002-implementer")   # read late
    doc = UV.load(cfg)
    doc.update(holds=[{"id": "h", "end": "x"}], rates={"claude:five_hour": [1.5]})
    UV.levels_path(cfg).write_text(json.dumps(doc), encoding="utf-8")
    note(cfg, tmp_path, event(at(1, 20), five=0.60), name="003-implementer")
    doc = UV.load(cfg)
    rec = doc["levels"]["claude:five_hour"]
    assert (rec["first_percent"], rec["percent"]) == (20.0, 60.0)
    assert doc["holds"] == [{"id": "h", "end": "x"}]
    assert doc["rates"] == {"claude:five_hour": [1.5]}
