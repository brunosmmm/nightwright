"""SPEC-0974: the setting advice rules on built facts."""
import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from nightwright.agentic import tuning as T
from nightwright.agentic import tuning_store as TS

pytestmark = pytest.mark.fast

NOW = dt.datetime(2026, 12, 29, 20, tzinfo=ZoneInfo("UTC"))
H = dt.timedelta(hours=1)


def at(day, hour):
    """`hour` o'clock, `day` days before NOW's date."""
    return dt.datetime(2026, 12, 29, tzinfo=ZoneInfo("UTC")) - dt.timedelta(days=day) + hour * H


def sample(day, hour, **kw):
    return {"at": at(day, hour), "span_s": 3600, "n": 120, "agents": 1, "tests": 1,
            "mem_available_mb": 8000, "cpu_busy": 0.5, "cpu_stall": 0.0, "mem_stall": 0.0,
            "io_stall": 0.0, **kw}


def run(n=0, day=2, hour=10, **kw):
    base = dict(id=f"c{n}:r", kind="persona", start=at(day, hour), end=at(day, hour + 1),
                peak_mb=2000.0, role="implementer", model="m1", backend="claude", cost=1.0)
    return T.Run(**{**base, **kw})


def facts(days=6, current=2, setting="agent_slots", **kw):
    """`days` days, each full from 10:00 to 16:00; two items wait 6 h and 1 h of it."""
    base = dict(
        setting=setting, machine="local", current=current,
        periods=[(at(d, 10), at(d, 16), True, current) for d in range(1, days + 1)],
        samples=[sample(d, h) for d in range(1, days + 1) for h in range(10, 16)],
        waits=[("a", at(1, 10), at(1, 13)), ("a", at(2, 10), at(2, 13)),
               ("b", at(1, 10), at(1, 11))],
        runs=[run()], top=10 ** 6)
    return T.Slots(**{**base, **kw})


def one(f):
    return T.finding(f, NOW)


def test_one_more_slot_with_baseline_and_promised_reduction():
    row = one(facts())
    assert (row["kind"], row["from"], row["to"], row["quantity"]) == \
        ("recommend", 2, 3, "waiting_hours")
    assert row["baseline"] == pytest.approx(6 * 7 / 6, abs=1e-3)        # 6 h of waiting over 6 days
    assert row["gain"] == pytest.approx(5 * 7 / 6, abs=1e-3)            # exactly one item waited 5 h
    assert row["evidence"]["items"] == 2 and row["evidence"]["waiting_hours"] == 6.0
    text = T.recommendation_text(row)
    assert "2 items waited 6.0 hours" in text and "5.8 fewer hours" in text and "per week" in text
    assert "7 hours" not in text                              # never added up over items
    evidence = T.evidence_text(row)
    assert "lowest free memory 8000 MB" in evidence and "0 kills, 0 stalls" in evidence


def test_below_the_minimum_says_what_there_is_and_what_is_needed():
    f = facts(days=2)
    row = one(f)
    assert row["kind"] == "not_enough_data" and row["reason"] == "2 of 5 days, 12 of 20 hours"
    idle = facts(samples=[sample(d, h, agents=0) for d in range(1, 7) for h in range(10, 16)])
    assert one(idle)["reason"] == "6 of 5 days, 0 of 20 hours"
    few = T.Memory(current=4000, ram_mb=32000, runs=[run(n, limit_mb=4000) for n in range(29)])
    assert one(few)["reason"] == "29 of 30 runs"
    other = T.Memory(current=4000, ram_mb=32000, runs=[run(n, limit_mb=8000) for n in range(40)])
    assert one(other)["reason"] == "0 of 30 runs"


def test_data_at_another_value_does_not_count():
    old = [(at(d, 10), at(d, 16), True, 2) for d in range(1, 7)]
    assert one(facts(current=3, periods=old))["reason"] == "0 of 5 days, 0 of 20 hours"
    # days 7 to 9 ran with another value: their waits, limit holds and stalls are not seen
    new = [(at(d, 10), at(d, 16), True, 3) for d in range(1, 7)]
    f = facts(current=3, periods=new + [(at(d, 10), at(d, 16), True, 2) for d in (7, 8, 9)],
              samples=[sample(d, h, mem_stall=0.5 if d > 6 else 0.0)
                       for d in range(1, 10) for h in range(10, 16)],
              waits=[("a", at(d, 10), at(d, 16)) for d in (7, 8, 9)],
              limited=[("a", at(d, 10), at(d, 16)) for d in (7, 8, 9)],
              runs=[run()] + [run(n, day=7 + n, timed_out=True) for n in range(3)])
    row = one(f)
    assert row["kind"] == "no_change" and "waited 0.0 hours" in row["reason"]
    assert row["evidence"]["stalls"] == 0


def samples_with(**kw):
    return [sample(d, h, **kw) for d in range(1, 7) for h in range(10, 16)]


@pytest.mark.parametrize("change, kind, word", [
    (dict(waits=[("a", at(1, 10), at(1, 13))]), "no_change", "under 4"),
    (dict(samples=samples_with(mem_available_mb=2400)), "no_room", "free memory"),
    (dict(samples=samples_with(cpu_busy=0.75)), "no_room", "cpu"),
    (dict(samples=samples_with(mem_stall=0.05)), "no_room", "memory (stalls)"),
    (dict(samples=samples_with(io_stall=0.20)), "no_room", "io"),
    (dict(runs=[run(), run(1, oom_kills=1)]), "no_change", "1 memory kills"),
    (dict(runs=[run(), run(1, timed_out=True)],
          samples=samples_with() + [sample(2, 10, mem_stall=0.11)]), "no_change", "1 stalls"),
    (dict(low=[(at(1, 11), at(1, 12))]), "no_change", "disk or temporary"),
    (dict(runs=[]), "not_enough_data", "no peak memory"),
])
def test_one_more_slot_needs_every_condition(change, kind, word):
    row = one(facts(**change))
    assert row["kind"] == kind and word in row["reason"], row


def test_the_boundary_of_free_memory_and_the_most_test_slots():
    assert one(facts(samples=samples_with(mem_available_mb=2500)))["kind"] == "recommend"
    row = one(facts(setting="test_slots", current=16, top=16))
    assert row["kind"] == "no_change" and "most" in row["reason"]


def test_usage_limits_as_the_cause():
    limited = [("x", at(3, 10), at(3, 16)), ("y", at(3, 10), at(3, 12))]
    f = facts(limited=limited, limits=[(at(3, 10), at(3, 16))],
              limited_backends={"claude": [(at(3, 10), at(3, 16))]},
              costs=[run(cost=3.0), run(1, role="reviewer", model="m2", cost=1.0),
                     run(2, role="other", backend="cursor", cost=50.0)])
    row = one(f)
    assert row["kind"] == "limit"                      # 6 h held, 6 h of slot waiting: a tie
    assert "held 2 items for 6.0 hours" in row["reason"]
    assert "only reach the limit sooner" in row["reason"]
    assert "implementer on m1, 75% of its run cost" in row["reason"]
    assert one(facts(limited=limited[1:]))["kind"] == "recommend"          # under 4 h
    less = facts(limited=[("x", at(3, 10), at(3, 15))])
    assert one(less)["kind"] == "recommend"            # 5 h held is less than 6 h of waiting


@pytest.mark.parametrize("setting", ["agent_slots", "test_slots"])
def test_waiting_during_a_usage_limit_or_hold_is_taken_out(setting):
    every = [(at(1, 10), at(1, 13)), (at(2, 10), at(2, 13))]
    row = one(facts(limits=every, setting=setting))
    assert row["evidence"]["waiting_hours"] == 0.0 and row["kind"] == "no_change"
    part = one(facts(limits=every[:1], setting=setting))
    assert part["evidence"]["waiting_hours"] == 3.0 and part["kind"] == "no_change"


def test_test_slot_waiting_counts_only_while_the_pool_was_full():
    free = [(at(d, 10), at(d, 16), False, 2) for d in range(1, 7)]
    assert one(facts(periods=free, setting="test_slots"))["evidence"]["waiting_hours"] == 0.0


def test_kills_and_stalls_give_one_fewer_slot_never_below_one():
    runs = [run(), run(1, oom_kills=1), run(2, oom_kills=1), run(3, timed_out=True)]
    samples = samples_with() + [sample(2, 10, io_stall=0.4)]
    row = one(facts(runs=runs, samples=samples))
    assert (row["kind"], row["to"], row["quantity"]) == ("recommend", 1, "bad_events")
    assert row["baseline"] == row["gain"] == pytest.approx(3 * 7 / 6, abs=1e-3)
    assert one(facts(runs=runs[:3], samples=samples))["kind"] == "no_change"       # only 2
    assert one(facts(current=1, runs=runs, samples=samples))["kind"] != "recommend"
    # own-limit kills say nothing about the machine
    own = [run(n, oom="out of memory: killed at the local memory limit (x)") for n in range(3)]
    assert one(facts(runs=own))["kind"] == "recommend" and one(facts(runs=own))["to"] == 3


def test_pressure_while_full_gives_one_fewer_slot():
    pressed = samples_with()
    for s in pressed[:4]:                          # 4 h of 36 h full: 11 percent
        s["cpu_stall"] = 0.5
    row = one(facts(samples=pressed))
    assert (row["kind"], row["to"], row["gain"]) == ("recommend", 1, 0)
    assert "no reduction" in T.recommendation_text(row)
    pressed[3]["cpu_stall"] = 0.0                  # 3 h: 8 percent
    assert one(facts(samples=pressed))["to"] == 3


def test_test_slots_are_judged_per_machine():
    box = facts(setting="test_slots", machine="box")
    assert (one(box)["kind"], one(box)["machine"]) == ("recommend", "box")
    assert "Test slots on box" in T.recommendation_text(one(box))
    slurm = facts(setting="test_slots", machine="slurm", measured=False)
    assert one(slurm)["reason"] == "not measured on this machine"


OWN = "out of memory: killed at the local memory limit (8 GB)"


@pytest.mark.parametrize("kw, kind", [
    (dict(), None),
    (dict(oom=OWN), "own"),
    (dict(oom="out of memory: killed because the machine ran out at 8 GB", limit_mb=8000,
          peak_mb=7999), "machine"),
    (dict(oom_kills=1, limit_mb=4000, peak_mb=3800), "own"),        # no message: 95 percent
    (dict(oom_kills=1, limit_mb=4000, peak_mb=3799), "machine"),
    (dict(oom_kills=1, limit_mb=4000, peak_mb=None), "machine"),
    (dict(oom_kills=1), "machine"),
    (dict(oom="out of memory: ended by the kernel's OOM killer, under its limit (x)",
          limit_mb=4000, peak_mb=3900), "own"),
    (dict(infra="oom"), "machine"),
])
def test_every_kill_shape_is_classified(kw, kind):
    assert T.kill_kind(run(**kw)) == kind


def memory(own=0, machine=0, current=4000, ram=32000, peak=1000.0):
    runs = [run(n, day=1 + n % 6, limit_mb=current, peak_mb=peak) for n in range(30)]
    runs += [run(100 + n, limit_mb=current, peak_mb=peak, oom=OWN) for n in range(own)]
    runs += [run(200 + n, limit_mb=current, peak_mb=peak, oom_kills=1) for n in range(machine)]
    return T.Memory(current=current, ram_mb=ram, runs=runs)


def test_a_higher_memory_limit_within_the_cap():
    row = one(memory(own=3))
    assert (row["kind"], row["from"], row["to"], row["quantity"]) == \
        ("recommend", 4000, 5000, "own_kills")
    assert row["baseline"] == row["gain"] == pytest.approx(3 * 7 / 6, abs=1e-3)
    assert one(memory(own=3, current=4100))["to"] == 5500            # rounded up to 500
    assert one(memory(own=3, ram=6000))["to"] == 4500                # 75 percent of RAM
    assert one(memory(own=3, ram=5000))["kind"] == "no_change"       # already over the cap
    assert one(memory(own=2))["kind"] == "no_change"
    row = one(memory(own=3, machine=2))                     # no raise; rule 5 lowers instead
    assert (row["to"], row["quantity"]) == (1500, "machine_kills")
    assert one(memory(own=3, machine=2, peak=2700.0))["kind"] == "no_change"


def test_a_lower_memory_limit_when_the_machine_ran_out():
    row = one(memory(machine=2))
    assert (row["kind"], row["to"], row["quantity"]) == ("recommend", 1500, "machine_kills")
    assert one(memory(machine=1))["kind"] == "no_change"
    assert one(memory(machine=2, peak=2700.0))["kind"] == "no_change"    # 1.5 x peak not below
    assert one(T.Memory(current=None, ram_mb=32000))["reason"] == "no limit set"


def applied(**kw):
    return {"from": 2, "to": 3, "quantity": "waiting_hours", "baseline": 7.0, "gain": 4.0, **kw}


def test_the_later_check():
    since = at(10, 0)
    quiet = facts(current=3, waits=[])
    got = T.check(applied(), quiet, since, NOW)
    assert got == {"status": "held", "baseline": 7.0, "gain": 4.0, "measured": 0.0, "final": True}
    # 6 h over 6 days is 7.0 a week: it fell by 0, below half of 4
    got = T.check(applied(), facts(current=3), since, NOW)
    assert (got["status"], got["measured"]) == ("not held", 7.0)
    assert T.check(applied(baseline=9.0), facts(current=3), since, NOW)["status"] == "held"
    assert T.check(applied(), quiet, at(6, 0), NOW) is None            # under 7 days
    assert T.check(applied(), facts(current=4), at(1, 0), NOW)["status"] == "void"
    assert T.check(applied(), None, since, NOW)["status"] == "void"
    short = T.check(applied(), facts(current=3, days=2), since, NOW)
    assert (short["status"], short["final"]) == ("not enough data", False)
    assert T.check(applied(), facts(current=3, days=2), at(28, 0), NOW)["final"]
    nothing = T.check(applied(gain=0), quiet, since, NOW)
    assert (nothing["status"], nothing["measured"]) == ("not enough data", 0.0)
    for c in (got, short):
        assert "baseline 7.0, promised reduction 4.0" in T.check_text(c)


def test_the_later_check_of_a_memory_change():
    rec = {"from": 4000, "to": 5000, "quantity": "own_kills", "baseline": 3.5, "gain": 3.5}
    got = T.check(rec, memory(current=5000), at(10, 0), NOW)
    assert (got["status"], got["measured"]) == ("held", 0.0)
    assert T.check(rec, memory(own=5, current=5000), at(10, 0), NOW)["status"] == "not held"


def test_a_dismissed_recommendation_stays_quiet_for_14_days_and_old_ones_go():
    doc = {}
    TS.reconcile(doc, [facts()], NOW)
    (rid, rec), = doc["records"].items()
    TS.reconcile(doc, [facts()], NOW)
    assert list(doc["records"]) == [rid]                        # the same one, not a second
    rec.update(status="dismissed", dismissed_at=NOW.isoformat())
    TS.reconcile(doc, [facts()], NOW)
    assert doc["findings"][0]["kind"] == "no_change" and list(doc["records"]) == [rid]
    assert "dismissed until" in doc["findings"][0]["reason"]
    rec["dismissed_at"] = (NOW - dt.timedelta(days=15)).isoformat()
    TS.reconcile(doc, [facts()], NOW)
    assert doc["findings"][0]["kind"] == "recommend" and len(doc["records"]) == 2
    open_id = doc["findings"][0]["id"]
    TS.reconcile(doc, [facts(waits=[])], NOW)
    assert doc["records"][open_id]["status"] == "expired"
    TS.reconcile(doc, [facts(waits=[])], NOW + dt.timedelta(days=91))
    assert doc["records"] == {}


def test_an_applied_record_is_checked_once_final():
    doc = {}
    TS.reconcile(doc, [facts()], NOW)
    (rid, rec), = doc["records"].items()
    rec.update(status="applied", applied_at=at(10, 0).isoformat())
    TS.reconcile(doc, [facts(current=3, waits=[])], NOW)
    assert doc["records"][rid]["check"]["status"] == "held"
    TS.reconcile(doc, [facts(current=2)], NOW)                 # final: not computed again
    assert doc["records"][rid]["check"]["status"] == "held"


def test_what_is_not_known_is_said():
    never_full = [(at(d, 10), at(d, 16), False, 2) for d in range(1, 7)]
    assert one(facts(periods=never_full))["reason"] == "no machine sample while the pool was full"
    limited = [("x", at(3, 10), at(3, 16))]
    assert "no run cost is recorded" in one(facts(limited=limited))["reason"]
    assert one(memory(own=3, ram=None))["kind"] == "no_change"              # no cap, no raise


def test_low_disk_and_kills_outside_the_counted_periods_do_not_block():
    outside = facts(low=[(at(8, 10), at(8, 11))],
                    runs=[run()] + [run(n, day=8, oom_kills=1) for n in range(1, 4)])
    assert one(outside)["kind"] == "recommend" and one(outside)["evidence"]["kills"] == 0


def test_a_memory_recommendation_names_its_evidence_and_weekly_gain():
    row = one(memory(own=3))
    evidence = T.evidence_text(row)
    assert "3 items had a run killed for memory" in evidence
    assert "33 runs, peak 1000 MB" in evidence and "3 kills at the limit" in evidence
    text = T.recommendation_text(row)
    assert "4000 MB to 5000 MB" in text and "3.5 fewer kills at the limit per week" in text


def test_a_run_at_its_time_limit_without_pressure_is_not_a_stall():
    runs = [run()] + [run(n, timed_out=True) for n in range(1, 4)]          # day 2, 10 to 11
    for samples in (samples_with(), samples_with() + [sample(2, 12, mem_stall=0.5)]):
        row = one(facts(runs=runs, samples=samples))
        assert row["evidence"]["stalls"] == 0
        assert (row["kind"], row["to"]) == ("recommend", 3)


# ---- rows merged by age (`machine_history.thin`) ----------------------------------------------

def peaked(day, hour, key, top):
    """An hourly row whose mean is calm and whose highest sample is `top`."""
    return sample(day, hour, peak={key: top}, **{key: 0.01})


@pytest.mark.parametrize("key", ["cpu_stall", "mem_stall", "io_stall"])
def test_a_run_shorter_than_a_merged_row_that_peaked_is_a_stall(key):
    short = run(1, timed_out=True, start=at(2, 10) + H / 3, end=at(2, 10) + 0.8 * H)
    row = one(facts(runs=[run(), short], samples=samples_with() + [peaked(2, 10, key, 0.5)]))
    assert row["evidence"]["stalls"] == 1 and row["kind"] == "no_change"
    calm = one(facts(runs=[run(), short], samples=samples_with() + [peaked(2, 10, key, 0.02)]))
    assert calm["evidence"]["stalls"] == 0 and calm["to"] == 3


@pytest.mark.parametrize("key, top, word", [("mem_stall", 0.05, "memory (stalls)"),
                                            ("io_stall", 0.20, "io")])
def test_there_is_no_room_when_merged_rows_peaked(key, top, word):
    row = one(facts(samples=[peaked(d, h, key, top) for d in range(1, 7) for h in range(10, 16)]))
    assert row["kind"] == "no_room" and word in row["reason"]


def test_a_spike_in_a_merged_row_does_not_make_it_count_as_pressured():
    row = one(facts(samples=[peaked(d, h, "cpu_stall", 0.9)
                             for d in range(1, 7) for h in range(10, 16)]))
    assert row["evidence"]["pressure_share"] == 0 and row["to"] == 3


def test_only_the_full_part_of_a_pressured_row_counts():
    half = [(at(d, 10), at(d, 16), False, 2) for d in range(1, 7)]
    half += [(at(1, 10) + H / 4, at(1, 10) + 3 * H / 4, True, 2)]          # full for 30 minutes
    row = one(facts(periods=half, samples=samples_with(cpu_stall=0.5)))
    assert row["evidence"]["pressure_share"] == 1.0
    # one sample ends at `at`: the 5 minutes before it, of which 1 was while the pool was full
    single = {**sample(1, 10, cpu_stall=0.5), "at": at(1, 10) + H / 4 + H / 60,
              "span_s": 300, "n": 1}
    row = one(facts(periods=half, samples=samples_with() + [single]))
    assert row["evidence"]["pressure_share"] == pytest.approx(60 / 1800, abs=1e-3)


def test_only_the_time_at_the_current_value_counts_as_hours():
    brief = [(at(d, 10), at(d, 10) + H / 10, True, 2) for d in range(1, 7)]
    assert one(facts(periods=brief))["reason"] == "6 of 5 days, 0 of 20 hours"


def test_a_sample_without_a_span_counts_at_its_instant():
    point = {**sample(2, 10, mem_stall=0.5), "span_s": 0, "n": 1}
    runs = [run(), run(1, timed_out=True)]
    assert one(facts(runs=runs, samples=samples_with() + [point]))["evidence"]["stalls"] == 1
    later = {**point, "at": at(2, 12)}
    assert one(facts(runs=runs, samples=samples_with() + [later]))["evidence"]["stalls"] == 0


def test_an_offered_record_older_than_90_days_is_kept():
    doc = {}
    TS.reconcile(doc, [facts()], NOW)
    (rid, rec), = doc["records"].items()
    rec["created_at"] = (NOW - dt.timedelta(days=91)).isoformat()
    TS.reconcile(doc, [facts()], NOW)
    assert list(doc["records"]) == [rid] and doc["findings"][0]["id"] == rid


# ---- SPEC-0979: a worker that runs its jobs under Slurm ----------------------------------------

def node_run(n, host="n1", day=None, hour=10, wait=0, **kw):
    """The one gate result of Slurm job `n`, which ran on `host` for an hour from `hour`."""
    day = 1 + n % 6 if day is None else day
    return run(n, day, hour, **{"id": f"c{n}:g1.0", "kind": "gate", "machine": "box",
                                "job": f"c{n}:g1", "host": host, "queue_s": wait,
                                "job_start": at(day, hour), "job_end": at(day, hour + 1), **kw})


def node_rows(*hosts, **kw):
    return [s for host in hosts for s in samples_with(host=host, **kw)]


def slurm(jobs=10, waited=0, runs=(), **kw):
    """Six full days on nodes n1 and n2; `jobs` jobs, the first `waited` 10 minutes in the queue."""
    got = [node_run(n, wait=600 if n < waited else 0) for n in range(jobs)]
    base = dict(setting="test_slots", machine="box", slurm=True, runs=got + list(runs),
                samples=node_rows("n1", "n2"))
    return facts(**{**base, **kw})


def test_slurm_one_more_slot_and_its_evidence():
    row = one(slurm(waited=0))
    assert (row["kind"], row["from"], row["to"], row["quantity"]) == \
        ("recommend", 2, 3, "waiting_hours")
    assert (row["evidence"]["nodes"], row["evidence"]["jobs"], row["evidence"]["queued_jobs"]) \
        == (2, 10, 0)
    assert "2 nodes; Slurm kept 0 of 10 jobs waiting" in T.evidence_text(row)
    single = one(slurm(samples=node_rows("n1")))
    assert "; 1 node; " in T.evidence_text(single)


def test_slurm_queue_blocks_one_more_slot_at_the_share():
    assert one(slurm(jobs=20, waited=1))["kind"] == "recommend"             # 5 percent
    row = one(slurm(jobs=20, waited=2))                                     # 10 percent
    assert row["kind"] == "no_room" and "Slurm's queue (2 of 20 jobs waited)" in row["reason"]
    assert "Slurm kept 2 of 20 jobs waiting" in T.evidence_text(row)
    both = one(slurm(waited=1, samples=node_rows("n1", mem_available_mb=100)))
    assert "free memory, Slurm's queue (1 of 10 jobs waited)" in both["reason"]


@pytest.mark.parametrize("wait, kind", [(60, "recommend"), (61, "no_room")])
def test_slurm_a_job_waited_only_over_a_minute(wait, kind):
    got = slurm(runs=[node_run(20, wait=wait)], jobs=9)
    assert one(got)["kind"] == kind


def test_slurm_needs_ten_jobs_only_where_one_more_slot_is_judged():
    row = one(slurm(jobs=9))
    assert (row["kind"], row["reason"]) == \
        ("not_enough_data", "9 of 10 jobs with a Slurm queue time")
    assert one(slurm(jobs=0, runs=[node_run(0, wait=None)]))["reason"] \
        == "0 of 10 jobs with a Slurm queue time"
    assert one(slurm(jobs=4, waits=[]))["kind"] == "no_change"
    days = one(slurm(samples=node_rows("n1")[:12]))
    assert (days["kind"], days["reason"]) == ("not_enough_data", "2 of 5 days, 12 of 20 hours")


@pytest.mark.parametrize("change", [
    dict(wait=None), dict(host=None), dict(job_start=None), dict(job_end=None),
    dict(day=8),                                        # outside the periods the pool was full
    dict(job="c0:g1"),                                  # a second result of a counted job
])
def test_slurm_which_jobs_are_judged(change):
    got = slurm(jobs=9, runs=[node_run(20, **{"day": 2, **change})])
    assert one(got)["reason"] == "9 of 10 jobs with a Slurm queue time"


def test_slurm_a_job_that_waited_while_the_pool_was_full_is_judged():
    late = dict(day=2, hour=18)                       # ran after the pool's full period
    assert one(slurm(jobs=9, runs=[node_run(20, wait=3 * 3600, **late)]))["evidence"]["jobs"] \
        == 10
    assert one(slurm(jobs=9, runs=[node_run(20, wait=3600, **late)]))["evidence"]["jobs"] == 9


def test_slurm_a_long_queue_never_means_fewer_slots():
    assert one(slurm(waited=10, waits=[]))["kind"] == "no_change"
    assert one(slurm(waited=10))["kind"] == "no_room"


def killed(n, **kw):
    return node_run(n, day=2, oom_kills=1, **kw)


def timed(n, **kw):
    return node_run(n, day=2, **{"timed_out": True, **kw})


@pytest.mark.parametrize("bad, pressure, kills, stalls", [
    (killed, {}, 0, 0),                                             # a calm node
    (killed, {"mem_stall": 0.11}, 3, 0),
    (killed, {"mem_stall": 0.10}, 3, 0),                            # at the threshold
    (killed, {"mem_stall": 0.09}, 0, 0),
    (killed, {"cpu_stall": 0.9, "io_stall": 0.9}, 0, 0),            # not memory: no kill
    (timed, {}, 0, 0),
    (timed, {"cpu_stall": 0.9}, 0, 3),
    (timed, {"io_stall": 0.4}, 0, 3),
    (lambda n: timed(n, timed_out=False, infra="slurm_timeout"), {"mem_stall": 0.5}, 0, 3),
])
def test_slurm_kills_and_timeouts_count_with_pressure_on_their_node(bad, pressure, kills,
                                                                    stalls):
    runs = [bad(n) for n in range(20, 23)]
    calm = node_rows("n1", "n2")
    own = one(slurm(runs=runs, samples=calm + [sample(2, 10, host="n1", **pressure)]))
    assert (own["evidence"]["kills"], own["evidence"]["stalls"]) == (kills, stalls)
    assert (own["kind"] == "recommend" and own["to"] == 1) is bool(kills + stalls)
    other = one(slurm(runs=runs, samples=calm + [sample(2, 10, host="n2", **pressure)]))
    assert (other["evidence"]["kills"], other["evidence"]["stalls"], other["to"]) == (0, 0, 3)


def ended(n, infra, gates=3, **kw):
    """The results of a job Slurm ended: every gate that never reported is marked."""
    return [node_run(n, day=2, id=f"c{n}:g1.{g}", infra=infra, **kw) for g in range(gates)]


@pytest.mark.parametrize("infra, pressure, kills, stalls", [
    ("oom", {"mem_stall": 0.5}, 1, 0),
    ("slurm_timeout", {"cpu_stall": 0.9}, 0, 1),
])
def test_slurm_a_job_counts_once_whatever_it_had_left_to_run(infra, pressure, kills, stalls):
    rows = node_rows("n1", "n2") + [sample(2, 10, host="n1", **pressure)]
    got = slurm(runs=ended(20, infra), samples=rows)
    row = one(got)
    assert (row["evidence"]["kills"], row["evidence"]["stalls"]) == (kills, stalls)
    assert (row["kind"], row.get("to")) != ("recommend", 1)
    # the later check of `bad_events` counts the same way: 1 job over 6 days
    record = applied(quantity="bad_events", baseline=3.5, gain=3.5)
    got.current, got.periods = 3, [(a, b, full, 3) for a, b, full, _ in got.periods]
    assert T.check(record, got, at(10, 0), NOW)["measured"] == pytest.approx(7 / 6, abs=1e-3)
    # three such jobs are three events
    three = one(slurm(runs=[r for n in (20, 21, 22) for r in ended(n, infra)], samples=rows))
    assert (three["evidence"]["kills"], three["evidence"]["stalls"]) == (3 * kills, 3 * stalls)
    assert (three["kind"], three["to"]) == ("recommend", 1)


def test_slurm_a_result_that_does_not_count_leaves_the_jobs_next_one_to_count():
    rows = node_rows("n1") + [sample(2, 10, host="n1", cpu_stall=0.9)]
    calm = node_run(20, day=2, id="c20:g1.0", oom_kills=1)             # no memory stall
    late = node_run(20, day=2, id="c20:g1.1", timed_out=True)
    got = one(slurm(runs=[calm, late], samples=rows))
    assert (got["evidence"]["kills"], got["evidence"]["stalls"]) == (0, 1)


@pytest.mark.parametrize("submit, began, ran, judged", [
    # submitted outside the full period; the wait in the queue and the job overlap it
    (8, 11, 12, True),
    # submitted while the pool was full; Slurm started it, and it ran, after the period
    (15, 20, 21, False),
])
def test_slurm_the_queue_window_is_of_the_jobs_own_times(submit, began, ran, judged):
    # as a job Slurm ended: the run's start and end are both the time of submit
    late = node_run(20, day=2, wait=3600, infra="slurm_timeout", start=at(2, submit),
                    end=at(2, submit), job_start=at(2, began), job_end=at(2, ran))
    got = one(slurm(jobs=10, runs=[late]))["evidence"]
    assert (got["jobs"], got["queued_jobs"]) == ((11, 1) if judged else (10, 0))


def test_slurm_pressure_on_one_node_counts_toward_the_pools_share():
    rows = node_rows("n1", "n2")
    for s in [s for s in rows if s["host"] == "n2"][:4]:     # 4 h of 36 h full: 11 percent
        s["cpu_stall"] = 0.5
    got = one(slurm(samples=rows))
    assert got["evidence"]["pressure_share"] == pytest.approx(4 / 36, abs=1e-3)
    assert (got["kind"], got["to"]) == ("recommend", 1)


def test_slurm_a_kill_reads_the_highest_memory_stall_of_a_merged_row():
    row = {**peaked(2, 10, "mem_stall", 0.5), "host": "n1"}
    got = one(slurm(runs=[killed(20)], samples=node_rows("n1", "n2") + [row]))
    assert got["evidence"]["kills"] == 1


def test_slurm_pressure_is_read_over_the_jobs_own_time():
    # a job Slurm ended: its result has no duration and starts at the time of submit (10:00)
    ended = [node_run(n, day=2, infra="slurm_timeout", start=at(2, 10), end=at(2, 10),
                      job_start=at(2, 13), job_end=at(2, 14)) for n in range(20, 23)]
    before = node_rows("n1") + [sample(2, 10, host="n1", cpu_stall=0.9)]
    assert one(slurm(runs=ended, samples=before))["evidence"]["stalls"] == 0
    during = node_rows("n1") + [sample(2, 13, host="n1", cpu_stall=0.9)]
    assert one(slurm(runs=ended, samples=during))["evidence"]["stalls"] == 3


@pytest.mark.parametrize("change", [
    dict(host=None), dict(job_start=None), dict(job_end=None),
    dict(job_start=at(2, 18), job_end=at(2, 19)),       # started outside the periods
])
def test_slurm_a_kill_without_a_known_node_time_is_not_counted(change):
    rows = node_rows("n1") + [sample(2, h, host="n1", mem_stall=0.5) for h in (10, 18)]
    got = one(slurm(runs=[killed(20, **change)], samples=rows))
    assert got["evidence"]["kills"] == 0


def test_slurm_a_kill_at_the_jobs_own_limit_is_not_counted():
    rows = node_rows("n1") + [sample(2, 10, host="n1", mem_stall=0.5)]
    got = one(slurm(runs=[killed(20, limit_mb=4000, peak_mb=3900.0)], samples=rows))
    assert got["evidence"]["kills"] == 0


def test_without_slurm_the_queue_and_the_node_are_not_read():
    got = one(slurm(slurm=False, waited=10, jobs=10, runs=[killed(20)]))
    assert got["evidence"]["kills"] == 1 and got["kind"] == "no_change"      # calm, still counted
    assert "jobs" not in got["evidence"] and "Slurm" not in T.evidence_text(got)
    assert one(slurm(slurm=False, waited=10, jobs=4))["kind"] == "recommend"


def test_slurm_the_later_check_is_not_held_when_the_wait_moved_to_slurm():
    since = at(10, 0)
    quiet = lambda **kw: slurm(current=3, waits=[], **kw)
    assert T.check(applied(), quiet(jobs=20, waited=1), since, NOW)["status"] == "held"
    got = T.check(applied(), quiet(jobs=20, waited=2), since, NOW)
    assert (got["status"], got["measured"], got["final"]) == ("not held", 0.0, True)
    assert T.check(applied(), quiet(jobs=0), since, NOW)["status"] == "held"   # none judged
    # a job that waited before the change was applied is not judged
    old = quiet(jobs=0, runs=[node_run(30, day=12, wait=600)])
    old.periods = old.periods + [(at(12, 10), at(12, 16), True, 3)]
    assert T.check(applied(), old, since, NOW)["status"] == "held"
    other = quiet(jobs=20, waited=2, slurm=False)
    assert T.check(applied(), other, since, NOW)["status"] == "held"
