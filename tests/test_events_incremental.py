"""SPEC-0695: the event log, the projection and the watchdog read only what is new (counted
parses and reads, not wall time), and stay exactly-once across crashes and replaced files."""
import datetime as dt
import fcntl
import io
import json
import os
import random
import subprocess
import sys
import threading

import pytest
import waits

from nightwright.agentic import events as E
from nightwright.agentic import quiet as QT
from nightwright.agentic import store as S
from nightwright.tui import agentic_model as AM

pytestmark = pytest.mark.fast

CID = "SPEC-0001-20261226-aaaa"
PARK = {"reason": "human", "detail": "d", "resume_to": "QUEUED"}


def _fresh():
    """Forget what this process has read, as a new process would."""
    E._INDEX.clear()
    E._FACTS.clear()
    E._FACTS_LOADED.clear()


@pytest.fixture
def cfg(tmp_path):
    _fresh()
    return {"data_dir": str(tmp_path), "config_dir": str(tmp_path / "config")}


def _campaign(cfg, cid=CID, state="IMPLEMENTING"):
    S.create_campaign(cfg, {"id": cid, "spec_id": cid[:9], "state": state,
                            "created_at": S.now_iso(), "updated_at": S.now_iso()})
    return cid


def _spy(monkeypatch, module, name):
    calls = []
    real = getattr(module, name)
    monkeypatch.setattr(module, name, lambda *a, **k: calls.append(a) or real(*a, **k))
    return calls


def _fill(cfg, n):
    path = E.events_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(
        {"schema": E.SCHEMA, "id": i, "ts": "2026-12-26T10:00:00+00:00",
         "type": "parked" if i % 7 == 0 else "note", "campaign": None,
         "data": {"text": "é" * (i % 50)}}, ensure_ascii=False) + "\n" for i in range(1, n + 1)))
    return path


def _types(cfg):
    return [e["type"] for e in E.read_since(cfg)]


@pytest.mark.parametrize("n", [50, 3000])
def test_append_and_idle_read_parse_a_bounded_number_of_lines(cfg, monkeypatch, n):
    _fill(cfg, n)
    parsed = _spy(monkeypatch, E, "_event_line")
    assert E.append(cfg, "note", data={"text": "x", "author": "t"})["id"] == n + 1
    assert len(parsed) == 1
    _fresh()
    parsed.clear()
    assert E.read_since(cfg, n + 1) == []
    assert E.read_id(cfg, n)["id"] == n
    assert E.count_since(cfg, n - 1) == 2
    assert len(E.read_since(cfg, 0, last=3)) == 3
    assert len(parsed) <= 6
    _fresh()
    parsed.clear()
    now = dt.datetime.now().astimezone()
    assert E.federation_rows(cfg, now) == [] and len(parsed) == 1


def test_reads_match_a_full_parse_on_a_damaged_log(cfg):
    path = _fill(cfg, 400)
    rng = random.Random(4)
    lines = path.read_bytes().splitlines(keepends=True)
    for i in rng.sample(range(400), 40):
        lines[i] = rng.choice([b"\n", b"junk\n", lines[i][:30] + b"\n", b"\xff\n", b"[1]\n",
                               lines[i].rstrip(b"\n")[:-3] + b"}\n"])
    lines.insert(200, b'{"id": "x"}\n' + b"y" * 200_000 + b"\n")
    path.write_bytes(b"".join(lines))
    full = [r for r in map(E._event_line, path.read_bytes().split(b"\n")) if r]
    for after in (*range(0, 402, 9), 399, 400):
        for types in (None, ["parked"], ["parked", "note"]):
            if rng.random() < 0.5:
                _fresh()
            want = [r for r in full if r["id"] > after and (not types or r["type"] in types)]
            assert E.read_since(cfg, after, types=types) == want
            assert E.read_since(cfg, after, types=types, last=5) == want[-5:]
        assert E.read_id(cfg, after) == next((r for r in full if r["id"] == after), None)


@pytest.mark.parametrize("tail", [b'{"schema": "nw.event.v1", "id": 6, "ts"', b"garbage\n", b"\n\n",
                                  b'{"id": 6}, "type": "note"}\n', b"\xff\xfe"])
def test_a_damaged_tail_does_not_repeat_or_lower_an_id(cfg, tail):
    path = _fill(cfg, 5)
    with open(path, "ab") as f:
        f.write(tail)
    _fresh()
    got = [E.append(cfg, "note", data={"text": "x", "author": "t"})["id"] for _ in range(2)]
    assert got == [6, 7]
    _fresh()
    assert [e["id"] for e in E.read_since(cfg)] == [1, 2, 3, 4, 5, 6, 7]


def test_a_complete_last_line_without_a_newline_counts(cfg):
    path = _fill(cfg, 5)
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    assert E.append(cfg, "note", data={"text": "x", "author": "t"})["id"] == 6
    assert [e["id"] for e in E.read_since(cfg, 4)] == [5, 6]


def test_idle_sync_in_a_fresh_process_reads_no_ledger(cfg, monkeypatch):
    parked = _campaign(cfg, "SPEC-0002-20261226-aaaa", "PARKED")
    S.append_event(cfg, parked, "park", PARK)
    _campaign(cfg)
    _campaign(cfg, "SPEC-0003-20261226-aaaa", "QUEUED")
    E.sync(cfg)
    before = E._projector_path(cfg).read_bytes()
    os.utime(E._projector_path(cfg), (1, 1))
    _fresh()
    parsed = _spy(monkeypatch, E, "_event_line")
    opened = _spy(monkeypatch, E, "_read_ledger_new")
    whole = _spy(monkeypatch, S, "read_ledger")
    offsets = []
    real = E.JT.read_from
    monkeypatch.setattr(E.JT, "read_from",
                        lambda f, start=0: offsets.append((f.name, start)) or real(f, start))
    assert E.sync(cfg) == []
    assert (len(parsed), opened, whole) == (0, [], [])
    assert E._projector_path(cfg).read_bytes() == before
    assert E._projector_path(cfg).stat().st_mtime > 1        # still says when it was synced

    ledger = str(S._ledger_path(cfg, CID))
    size = os.path.getsize(ledger)
    S.append_event(cfg, CID, "park", PARK)
    whole.clear()
    offsets.clear()
    _fresh()
    assert [e["type"] for e in E.sync(cfg)] == ["parked"]
    assert offsets == [(ledger, size)] * 2 and whole == []       # the watchdog, the projection


@pytest.mark.parametrize("content", ["{", "[]", '{"x": 1}', '{"x": {"sig": 1}}', None])
def test_a_broken_facts_cache_is_ignored(cfg, content):
    _campaign(cfg)
    S.append_event(cfg, CID, "park", PARK)
    want = [k for k, *_ in E.watchdog_checks(cfg)]
    path = E._facts_path(cfg)
    assert path.is_file()
    if content is None:
        path.unlink()
        path.mkdir()                                 # cannot be read or replaced
    else:
        path.write_text(content)
    _fresh()
    assert [k for k, *_ in E.watchdog_checks(cfg)] == want
    assert E.park_entries(cfg, CID)[0]["type"] == "park"


def test_facts_follow_the_ledger(cfg):
    _campaign(cfg)
    assert E._open_run(cfg, CID) is None and E.park_entries(cfg, CID) == []
    path = S._ledger_path(cfg, CID)

    def add(**rec):
        with open(path, "a") as f:
            f.write(json.dumps({"ts": "2026-12-26T10:00:00+00:00", **rec}) + "\n")
    add(seq=10, type="run.start", run_id="1")
    add(seq=11, type="run.start", run_id="2")
    assert E._open_run(cfg, CID)["run_id"] == "2"
    add(seq=12, type="run.end", run_id="2")
    assert E._open_run(cfg, CID)["run_id"] == "1"
    add(seq=13, type="run.end", run_id="1")
    assert E._open_run(cfg, CID) is None
    add(seq=14, type="park")
    add(seq=15, type="note", text="a", author="conductor")
    add(seq=16, type="note", text="b", provenance="edit")
    assert [e["seq"] for e in E.park_entries(cfg, CID)] == [14, 15]
    path.write_text("")
    add(seq=1, type="run.start", run_id="9")                     # replaced: folded from scratch
    assert E._open_run(cfg, CID)["run_id"] == "9" and E.park_entries(cfg, CID) == []


def test_a_replaced_or_truncated_ledger_projects_nothing_twice(cfg):
    _campaign(cfg)
    for _ in range(3):
        S.append_event(cfg, CID, "park", PARK)
    E.sync(cfg)
    assert _types(cfg).count("parked") == 3
    path = S._ledger_path(cfg, CID)
    whole = path.read_bytes()
    path.write_bytes(b"".join(whole.splitlines(keepends=True)[:-1]))       # truncated
    E.sync(cfg)
    os.replace(_copy(path, whole), path)                                   # and replaced
    E.sync(cfg)
    assert _types(cfg).count("parked") == 3
    S.append_event(cfg, CID, "park", PARK)
    E.sync(cfg)
    assert _types(cfg).count("parked") == 4


def _copy(path, data):
    new = path.with_suffix(".new")
    new.write_bytes(data)
    return new


@pytest.mark.parametrize("lose_state", [False, True])
def test_a_crash_between_append_and_save_repeats_nothing(cfg, monkeypatch, lose_state):
    _campaign(cfg)
    if not lose_state:
        E.sync(cfg)
    S.append_event(cfg, CID, "park", PARK)
    S.append_event(cfg, CID, "park", PARK)
    with monkeypatch.context() as m:
        def die(*a):
            raise RuntimeError("killed")
        m.setattr(E, "_save_projector", die)
        with pytest.raises(RuntimeError):
            E.sync(cfg)
    assert _types(cfg).count("parked") == 2
    _fresh()
    S.append_event(cfg, CID, "park", PARK)
    E.sync(cfg)
    seqs = [e["source"]["ledger_seq"] for e in E.read_since(cfg, 0, types=["parked"])]
    assert len(seqs) == 3 == len(set(seqs))


def test_a_replaced_log_is_read_from_the_start_and_still_projects(cfg):
    _campaign(cfg)
    S.append_event(cfg, CID, "park", PARK)
    E.sync(cfg)
    _fill(cfg, 2)
    S.append_event(cfg, CID, "park", PARK)
    assert [e["type"] for e in E.sync(cfg)] == ["parked"]
    assert [e["id"] for e in E.read_since(cfg)] == [1, 2, 3]


def test_concurrent_syncs_project_and_fire_once(cfg):
    _campaign(cfg)
    for _ in range(5):
        S.append_event(cfg, CID, "park", PARK)
    gate = threading.Barrier(4)

    def go():
        gate.wait()
        E.sync(cfg)
    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        waits.join(t)
    types = _types(cfg)
    assert types.count("parked") == 5 and types.count("runner_dead") == 1
    ids = [e["id"] for e in E.read_since(cfg)]
    assert ids == list(range(1, len(ids) + 1))


def test_the_watchdog_and_the_ping_are_read_before_the_lock(cfg, monkeypatch):
    _campaign(cfg)
    E.sync(cfg, ping=True)

    def free(real):
        def inner(*a, **k):
            with open(E._lock_path(cfg), "a") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)      # raises when held
            looked.append(real.__name__)
            return real(*a, **k)
        return inner
    looked = []
    monkeypatch.setattr(E, "watchdog_checks", free(E.watchdog_checks))
    monkeypatch.setattr(E, "ping_digest", free(E.ping_digest))
    later = dt.datetime.now().astimezone() + dt.timedelta(hours=1)
    assert "conductor_ping" in [e["type"] for e in E.sync(cfg, now=later, ping=True)]
    assert looked == ["watchdog_checks", "ping_digest"]


def test_an_older_look_neither_repeats_nor_clears_a_condition(cfg):
    _campaign(cfg)
    seen, look = E._load_projector(cfg), E._look(cfg, None)
    assert "runner_dead" in [c[0] for c in look["checks"]]
    E.sync(cfg)                                      # another process fires it meanwhile
    proj = E._load_projector(cfg)
    assert E._watch(cfg, proj, None, seen, look) == [] and "runner_dead" in proj["conditions"]
    assert E._watch(cfg, proj, None, seen, {**look, "checks": []}) == []
    assert "runner_dead" in proj["conditions"]


def test_a_condition_whose_campaign_moved_waits_for_the_next_sync(cfg):
    _campaign(cfg)
    look = E._look(cfg, None)
    look["checks"] = [("k", "campaign_silent", CID, {"state": "IMPLEMENTING", "silent_s": 1})]
    S.append_event(cfg, CID, "park", PARK)
    proj = E._load_projector(cfg)
    assert E._watch(cfg, proj, None, E._load_projector(cfg), look) == []
    assert "k" not in proj["conditions"]
    look["campaigns"] = E._campaign_sigs(cfg)
    assert len(E._watch(cfg, proj, None, E._load_projector(cfg), look)) == 1


# ---- pings ------------------------------------------------------------------------------

def _digest(n_revise, n_parked, n_human=1):
    parks = [{"campaign": f"c{i}", "owner": "conductor", "decided": False, "parked_for_s": 60 * i,
              "detail": "x" * 500} for i in range(n_parked)]
    parks += [{"campaign": f"h{i}", "owner": "human", "decided": False} for i in range(n_human)]
    return {"blocked": [], "stuck": [], "waiting": [], "ready_not_admitted": [], "parked": parks,
            "revise_pending": [{"spec_id": f"SPEC-{i:04}", "stale": True} for i in range(n_revise)],
            "counts": {"parked": len(parks), "undecided_parks": n_parked}}


@pytest.mark.parametrize("sizes", [(0, 0), (3, 2), (194, 70)])
def test_consumers_read_old_and_new_pings_alike(sizes):
    old = _digest(*sizes)
    new = E.compact_ping(old)
    assert E.compact_ping(new) == new and new["counts"] == old["counts"]
    assert new["revise_pending"]["count"] == sizes[0] and new["parked"]["count"] == sizes[1] + 1
    assert len(new["revise_pending"]["ids"]) == min(sizes[0], E.PING_IDS_MAX)
    assert len(json.dumps(new)) < 4500
    assert QT.ping_fingerprint(old) == QT.ping_fingerprint(new)
    assert AM._ping_lines(old) == AM._ping_lines(new)
    lines = [E.summary_line({"id": 1, "type": "conductor_ping", "data": d}) for d in (old, new)]
    assert lines[0] == lines[1] and f"revise_pending={sizes[0]} " in lines[0]


def test_a_change_past_the_listed_ids_changes_the_fingerprint():
    old = _digest(80, 0)
    fewer = {**old, "revise_pending": old["revise_pending"][:-1]}
    assert QT.ping_fingerprint(old) != QT.ping_fingerprint(fewer)
    assert any(i.startswith("+30 more") for _c, i in QT.ping_fingerprint(old))


@pytest.mark.parametrize("bad", [None, 3, "x", [1], {}, {"ids": 4}, {"ids": [1], "count": "z"}])
def test_a_hand_edited_ping_does_not_break_a_consumer(bad):
    data = {"revise_pending": bad, "parked": bad}
    QT.ping_fingerprint(data)
    AM._ping_lines(data)
    E.summary_line({"id": 1, "type": "conductor_ping", "data": data})


def test_a_sent_ping_is_compact(cfg, monkeypatch):
    monkeypatch.setattr(E, "ping_digest", lambda *a, **k: _digest(194, 1))
    E.sync(cfg, ping=True)
    later = dt.datetime.now().astimezone() + dt.timedelta(hours=1)
    E.sync(cfg, now=later, ping=True)
    (ping,) = E.read_since(cfg, 0, types=["conductor_ping"])
    assert ping["data"]["revise_pending"]["count"] == 194
    assert len(ping["data"]["revise_pending"]["ids"]) == 50 and "rows" not in ping["data"]


# ---- the lock ---------------------------------------------------------------------------

@pytest.fixture
def holder(cfg, tmp_path):
    """Another process that holds `events.lock` until its stdin closes."""
    ready = tmp_path / "ready"
    code = ("import sys, pathlib\nfrom nightwright.agentic import events as E\n"
            "with E._locked(E._lock_path({'data_dir': sys.argv[1]})):\n"
            "    pathlib.Path(sys.argv[2]).touch()\n    sys.stdin.read()\n")
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(ready)],
                         stdin=subprocess.PIPE)
    try:
        assert waits.until(ready.exists)
        yield p
    finally:
        p.stdin.close()
        p.wait(waits.WAIT_S)


def test_a_held_lock_raises_and_names_the_holder(cfg, holder, monkeypatch):
    monkeypatch.setattr(E, "LOCK_DEADLINE_S", 0.1)
    with pytest.raises(E.EventsLocked, match=rf"events\.lock is still held by pid {holder.pid} \("):
        E.sync(cfg)


def test_an_append_outwaits_a_held_lock_and_is_not_lost(cfg, holder, monkeypatch, capsys):
    monkeypatch.setattr(E, "LOCK_DEADLINE_S", 0.1)
    err, done = [], []
    t = threading.Thread(target=lambda: done.append(
        E.append(cfg, "note", data={"text": "x", "author": "t"})), daemon=True)
    t.start()
    assert waits.until(lambda: err.append(capsys.readouterr().err) or "waiting" in "".join(err))
    assert t.is_alive() and not done
    holder.stdin.close()
    t.join(waits.WAIT_S)
    assert [e["id"] for e in E.read_since(cfg, 0, types=["note"])] == [done[0]["id"]]
    assert "".join(err).count(f"held by pid {holder.pid} (") == 1


def test_a_follower_survives_a_held_lock(cfg, holder, monkeypatch, capsys):
    _campaign(cfg)
    S.append_event(cfg, CID, "park", PARK)
    monkeypatch.setattr(E, "LOCK_DEADLINE_S", 0.1)
    out = io.StringIO()
    t = threading.Thread(target=E.follow, args=(cfg, "r"), daemon=True, kwargs={
        "out": out, "poll_s": 0.05, "types": ["parked"], "max_events": 1, "from_start": True,
        "code_root": None})
    seen = []
    t.start()
    assert waits.until(lambda: seen.append(capsys.readouterr().err) or "retrying" in "".join(seen))
    assert out.getvalue() == ""
    monkeypatch.setattr(E, "LOCK_DEADLINE_S", waits.WAIT_S)
    holder.stdin.close()
    waits.join(t)
    assert json.loads(out.getvalue())["type"] == "parked"


# ---- the review list in the digest ------------------------------------------------------------

def test_the_review_list_asks_git_once_per_directory(tmp_path, monkeypatch):
    from nightwright import specs as SP
    from nightwright.agentic import spec_review as SR
    repo = tmp_path / "repo"
    specs = repo / "docs" / "specs"
    specs.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    cfg = {"data_dir": str(tmp_path / "data"), "specs_dir": str(specs)}
    asked, ask = [], SP._ask_git_checkout
    monkeypatch.setattr(SP, "_ask_git_checkout", lambda cwd: asked.append(str(cwd)) or ask(cwd))

    def reviewed(n):
        path = specs / f"{n:04d}-t.md"
        path.write_text(f"---\nid: SPEC-{n:04d}\ntitle: t\nstatus: accepted\n---\n# t\n")
        SR.save_review(cfg, {"spec_id": f"SPEC-{n:04d}", "spec_sha256": SR.spec_sha256(path),
                             "verdict": "revise", "repo_root": str(repo), "findings": [],
                             "reviewed_at": "2026-12-01T00:00:00Z"})
    reviewed(1)
    one = SR.all_latest_reviews(cfg)
    first, asked[:] = len(asked), []
    for n in range(2, 8):
        reviewed(n)
    rows = SR.all_latest_reviews(cfg)
    assert [r["matches_current"] for r in one + rows] == [True] * 8
    assert 0 < len(asked) == first                  # not once more per spec
    asked[:] = []
    SP._git_checkout(repo), SP._git_checkout(repo)
    assert len(asked) == 2                          # nothing is kept after the pass


def test_herdr_reads_the_digest_without_the_review_list(tmp_path, monkeypatch):
    from nightwright.agentic import herdr_watch as HW
    cfg = {"data_dir": str(tmp_path)}
    full = E.ping_digest(cfg)
    monkeypatch.setattr(E, "revise_pending_items", lambda cfg: pytest.fail("read the reviews"))
    short = E.ping_digest(cfg, reviews=False)
    assert short["counts"] == full["counts"] and set(full) - set(short) == {"revise_pending"}
    assert HW.Watcher(cfg, client=None).snapshot()["escalations"] == 0
