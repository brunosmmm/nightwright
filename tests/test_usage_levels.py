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
