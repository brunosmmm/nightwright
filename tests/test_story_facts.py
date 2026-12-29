"""SPEC-0970: the fixed sentences about what went wrong, the usage-limit pauses and the count of
automatic decisions, from nw's records."""
import datetime as dt

import pytest

from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as EV
from nightwright.agentic import store
from nightwright.agentic import story_facts as SF
from nightwright.agentic import system_timeline as TL

pytestmark = pytest.mark.fast

NOW = 1_800_000_000
HOUR, DAY = 3600, 86400
START = NOW - DAY


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat(timespec="seconds")


def at(h):
    """`h` hours into the period of one day that ends now."""
    return START + int(h * HOUR)


@pytest.fixture
def cfg(tmp_path):
    return {"data_dir": str(tmp_path)}


def record(cfg, kind, what, start, end=None, **fields):
    TL.log_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    TL._append(cfg, [TL._record(kind, what, iso(start), source="test",
                                end=None if end is None else iso(end),
                                subject=tuple(str(v) for v in fields.values()), **fields)])


def facts(cfg, *projects, start=START):
    return SF.facts(cfg, {"week": (start, list(projects or ["P"]))}, NOW)["week"]


def wrong(cfg, project="P"):
    return facts(cfg, project)["projects"][project]["wrong"]


def texts(cfg, project="P"):
    return [s["text"] for s in wrong(cfg, project)]


def event(cfg, type_, epoch, *, project="P", campaign=None, data=None):
    data = data or ({"reason": "r", "detail": "d", "resume_to": "GATING"}
                    if type_ == "parked" else {})
    EV.append(cfg, type_, project=project, campaign=campaign, data=data, ts=iso(epoch))


def campaign(cfg, cid, state):
    store.write_state(cfg, cid, {"id": cid, "state": state})


# ---- the table --------------------------------------------------------------------------------

def test_one_record_of_every_kind_gives_exactly_the_sentences_of_the_table(cfg):
    a, b = at(1), at(2)
    record(cfg, "settings", "changed", a, a, scope="user")
    record(cfg, "settings", "invalid", a, a, scope="user")
    record(cfg, "slots", "full", a, b, pool="gate")
    record(cfg, "usage", "level", a, b, backend="claude")
    record(cfg, "runner", "up", a, b)
    record(cfg, "main", "failing", a, b, project="P")
    record(cfg, "machine", "updating", a, b, machine="m1")
    record(cfg, "machine", "up", a, b, machine="m1")
    assert wrong(cfg) == []
    record(cfg, "machine", "down", a, b, machine="zed")
    record(cfg, "machine", "off", a, b, machine="box")
    record(cfg, "machine", "draining", a, b, machine="mid")
    record(cfg, "resource", "oom_kill", a, a, machine="local")
    record(cfg, "resource", "low_memory", a, b, machine="local")
    record(cfg, "resource", "low_disk", a, b, machine="local")
    record(cfg, "resource", "low_temp", a, b, machine="local")
    record(cfg, "runner", "draining", at(5), at(6))
    record(cfg, "runner", "stopped", at(7), at(8))
    record(cfg, "usage", "held", a, b, backend="claude")
    record(cfg, "backend", "limited", a, b, backend="cursor")
    record(cfg, "backend", "limited", a, None, backend="claude")
    assert texts(cfg) == [
        "The Claude usage limit stopped work once. It still holds.",
        "The cursor usage limit stopped work once. Work went on by itself.",
        "Work was held once to save usage.",
        "nw was not starting new work twice.",
        "Temporary space ran low once.",
        "Disk space ran low once.",
        "Memory ran low once.",
        "A run was killed for lack of memory once.",
        "Worker box was out of service once.",
        "Worker mid was out of service once.",
        "Worker zed was out of service once."]
    found = wrong(cfg)
    assert found[0]["spans"] == [[iso(a), None]]
    assert found[1]["spans"] == [[iso(a), iso(b)]]
    assert found[3]["spans"] == [[iso(at(5)), iso(at(6))], [iso(at(7)), iso(at(8))]]


# ---- planned restarts, SPEC-0976 --------------------------------------------------------------

def stop(cfg, begin, minutes, what="stopped", why="code_changed", planned=False):
    """A runner record from hour `begin`, `minutes` long; None is still open."""
    rec = TL._record("runner", what, iso(at(begin)), source="test", why=why,
                     end=None if minutes is None else iso(at(begin) + int(minutes * 60)))
    if planned:
        rec["planned"] = True
    TL.log_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    TL._append(cfg, [rec])


STARTING = "nw was not starting new work once."


@pytest.mark.parametrize("why,planned", [("code_changed", False), ("signal", True),
                                         ("code changed", False)])
@pytest.mark.parametrize("minutes,counted", [(1, False), (10, False), (10.1, True)])
def test_a_planned_stop_counts_only_when_it_lasts_over_ten_minutes(cfg, why, planned, minutes,
                                                                   counted):
    stop(cfg, 1, minutes, why=why, planned=planned)
    assert texts(cfg) == ([STARTING] if counted else [])


@pytest.mark.parametrize("ago,counted", [(9, False), (11, True)])
def test_an_open_planned_stop_is_measured_to_now(cfg, ago, counted):
    stop(cfg, 24 - ago / 60, None)
    assert texts(cfg) == ([STARTING] if counted else [])


def test_the_length_of_a_planned_stop_is_its_own_not_the_part_in_the_period(cfg):
    stop(cfg, -0.25, 16)                       # 15 minutes before the period, 1 inside
    assert texts(cfg) == [STARTING]


def test_a_planned_drain_is_left_out_however_long(cfg):
    stop(cfg, 1, 120, what="draining", why="code changed")
    stop(cfg, 4, None, what="draining", why="code changed")
    assert wrong(cfg) == []


@pytest.mark.parametrize("why", ["silent restart", "crash: Boom", "signal",
                                 "no runner holds the queue lease"])
def test_an_unplanned_stop_is_counted_however_short(cfg, why):
    stop(cfg, 1, 1, why=why)
    assert texts(cfg) == [STARTING]


def test_a_left_out_span_neither_joins_nor_lengthens_a_counted_one(cfg):
    stop(cfg, 1, 6, why="signal")
    stop(cfg, 1.1, 6, what="draining", why="code changed")     # would join and lengthen both
    stop(cfg, 1.2, 6)
    stop(cfg, 1.3, 6, why="signal")
    found, = wrong(cfg)
    assert found["text"] == "nw was not starting new work twice."
    assert found["spans"] == [[iso(at(1)), iso(at(1) + 360)],
                              [iso(at(1.3)), iso(at(1.3) + 360)]]


# ---- scoping, spans and pauses ----------------------------------------------------------------

def test_a_record_with_a_project_counts_only_there_and_the_rest_everywhere(cfg):
    record(cfg, "resource", "oom_kill", at(1), at(1), project="P")
    record(cfg, "resource", "low_disk", at(1), at(2), backend="cursor")
    found = facts(cfg, "P", "Q")["projects"]
    assert [s["text"] for s in found["P"]["wrong"]] == [
        "Disk space ran low once.", "A run was killed for lack of memory once."]
    assert [s["text"] for s in found["Q"]["wrong"]] == ["Disk space ran low once."]


def test_a_record_outside_the_period_does_not_count(cfg):
    record(cfg, "resource", "low_disk", START - HOUR, START)        # ends as the period starts
    record(cfg, "resource", "low_memory", NOW, None)                # starts as it ends
    record(cfg, "backend", "limited", START - 2 * HOUR, START - HOUR, backend="claude")
    got = facts(cfg)
    assert got["projects"]["P"]["wrong"] == [] and got["pauses"] == []


def test_spans_are_clipped_and_overlapping_or_touching_ones_count_once(cfg):
    record(cfg, "resource", "low_disk", START - HOUR, at(2), machine="a")    # clipped
    record(cfg, "resource", "low_disk", at(2), at(3), machine="b")           # touching
    record(cfg, "resource", "low_disk", at(4), at(6), machine="c")
    record(cfg, "resource", "low_disk", at(5), at(5.5), machine="d")         # inside
    record(cfg, "resource", "low_disk", at(8), NOW + HOUR, machine="e")      # clipped at the end
    record(cfg, "resource", "low_memory", at(1), None, machine="a")
    record(cfg, "resource", "low_memory", at(3), at(4), machine="b")         # inside an open one
    record(cfg, "resource", "low_temp", at(1), at(2), machine="a")
    record(cfg, "resource", "low_temp", at(1.5), None, machine="b")          # opens the span
    record(cfg, "resource", "oom_kill", at(1), at(1), machine="a")
    record(cfg, "resource", "oom_kill", at(2), at(2), machine="a")
    record(cfg, "resource", "oom_kill", at(3), at(3), machine="a")
    temp, disk, memory, oom = wrong(cfg)
    assert temp == {"text": "Temporary space ran low once.", "spans": [[iso(at(1)), None]]}
    assert disk == {"text": "Disk space ran low 3 times.", "spans": [
        [iso(START), iso(at(3))], [iso(at(4)), iso(at(6))], [iso(at(8)), iso(NOW)]]}
    assert memory == {"text": "Memory ran low once.", "spans": [[iso(at(1)), None]]}
    assert oom["text"] == "A run was killed for lack of memory 3 times."


def test_pauses_are_the_merged_usage_limit_spans_of_every_backend(cfg):
    record(cfg, "backend", "limited", START - HOUR, at(2), backend="claude")
    record(cfg, "backend", "limited", at(1), at(3), backend="cursor")
    record(cfg, "backend", "limited", at(5), None, backend="claude")
    record(cfg, "usage", "held", at(4), at(4.5), backend="claude")           # no pause
    got = facts(cfg)
    assert got["pauses"] == [[iso(START), iso(at(3))], [iso(at(5)), iso(NOW)]]
    assert got["projects"]["P"]["wrong"][0]["text"] == (
        "The Claude usage limit stopped work twice. It still holds.")


# ---- the event sentences ----------------------------------------------------------------------

def test_the_event_sentences_count_the_projects_events_in_the_period(cfg):
    for cid, state in (("a", "MERGED"), ("b", "PARKED"), ("c", "ABANDONED"), ("d", "GATING"),
                       ("old", "MERGED"), ("other", "MERGED")):
        campaign(cfg, cid, state)
    for cid in ("a", "b", "c", "d", "a"):                   # "a" parked twice: one item
        event(cfg, "parked", at(1), campaign=cid)
    event(cfg, "parked", START - 1, campaign="old")
    event(cfg, "parked", at(1), campaign="other", project="Q")
    event(cfg, "abandoned", START, campaign="c")            # the first second counts
    event(cfg, "abandoned", at(2), campaign="e")
    event(cfg, "abandoned", START - 1, campaign="old")
    event(cfg, "abandoned", at(2), campaign="other", project="Q")
    for cid, when, project in (("f", at(1), "P"), ("f", at(2), "P"), ("g", at(2), "P"),
                               ("h", START - 1, "P"), ("i", at(2), "Q")):
        event(cfg, "red_main_fix_opened", when, project=project,
              data={"campaign": cid, "kind": "fix", "attempt": 1})
    assert wrong(cfg) == [{"text": text, "spans": []} for text in (
        "4 items stopped in the period. 2 of them went on.",
        "2 items were given up.",
        "The main branch was failing: 2 fix items were opened.")]


@pytest.mark.parametrize("state, ending", [
    ("MERGED", "It went on."), ("PARKED", "It did not go on."),
    ("ABANDONED", "It did not go on."), (None, "It did not go on.")])   # None: no state to read
def test_one_stopped_item(cfg, state, ending):
    if state:
        campaign(cfg, "a", state)
    event(cfg, "parked", at(1), campaign="a")
    assert texts(cfg) == [f"1 item stopped in the period. {ending}"]


def test_several_stopped_items_of_which_none_went_on(cfg):
    for cid in ("a", "b"):
        campaign(cfg, cid, "PARKED")
        event(cfg, "parked", at(1), campaign=cid)
    assert texts(cfg) == ["2 items stopped in the period. None of them went on."]


def test_one_item_given_up_and_one_fix_item(cfg):
    event(cfg, "abandoned", at(1), campaign="a")
    event(cfg, "red_main_fix_opened", at(1), data={"campaign": "b", "kind": "fix", "attempt": 1})
    assert texts(cfg) == ["1 item was given up.",
                          "The main branch was failing: 1 fix item was opened."]


def test_no_records_and_no_events_give_nothing(cfg):
    assert facts(cfg) == {"pauses": [], "projects": {"P": {"wrong": [], "decided_auto": 0}}}


def test_rows_that_name_no_time_or_no_item_are_left_out(cfg):
    TL.log_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    TL._append(cfg, [TL._record("resource", "low_disk", "when?", source="test")])
    event(cfg, "abandoned", at(1))                          # no campaign
    event(cfg, "abandoned", NOW + 1, campaign="a")          # after the period
    answered(cfg, 1, at(1), answered_at=None)
    answered(cfg, 2, NOW + 1)
    assert facts(cfg)["projects"]["P"] == {"wrong": [], "decided_auto": 0}


# ---- unreadable records -----------------------------------------------------------------------

def unreadable(*args, **kw):
    raise OSError("no")


@pytest.mark.parametrize("module, name, pauses", [(TL, "periods", 0), (EV, "read_since", 1)])
def test_unreadable_records_make_wrong_null_only(cfg, monkeypatch, module, name, pauses):
    record(cfg, "backend", "limited", at(1), at(2), backend="claude")
    answered(cfg, 1, at(1))
    monkeypatch.setattr(module, name, unreadable)
    got = facts(cfg)
    assert got["projects"]["P"] == {"wrong": None, "decided_auto": 1}
    assert len(got["pauses"]) == pauses


def test_gaps_of_the_timeline_do_not_make_wrong_null(cfg):
    record(cfg, "resource", "low_disk", at(1), at(2))
    with TL.log_path(cfg).open("a") as f:
        f.write("not a record\n")
    assert TL.periods(cfg, now=dt.datetime.fromtimestamp(NOW, dt.timezone.utc))[1]
    assert texts(cfg) == ["Disk space ran low once."]


# ---- decided automatically --------------------------------------------------------------------

def answered(cfg, n, when, *, project="P", auto=True, **fields):
    ESC._write(cfg, {"id": f"ESC-{n:04d}", "status": "answered", "project": project,
                     "answer": {"kind": "choose", **({"auto": True} if auto else {})},
                     "answered_at": iso(when), **fields})


def test_decided_auto_counts_the_projects_auto_answers_in_the_period(cfg):
    answered(cfg, 1, NOW - 3 * DAY)                                 # older than a day
    answered(cfg, 2, NOW - 8 * DAY)                                 # before the week
    answered(cfg, 3, NOW - HOUR, auto=False, answer_history=[       # the human replaced it
        {"answer": {"kind": "choose", "auto": True}, "answered_at": iso(NOW - 2 * HOUR)}])
    answered(cfg, 4, NOW - HOUR, project="Q")
    ESC._write(cfg, {"id": "ESC-0005", "status": "open", "project": "P",
                     "created_at": iso(NOW - HOUR)})
    got = facts(cfg, "P", "Q", start=NOW - 7 * DAY)["projects"]
    assert (got["P"]["decided_auto"], got["Q"]["decided_auto"]) == (1, 1)
