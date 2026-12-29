"""SPEC-0744: a wait on an idea includes the parts split off its spec."""
import logging

import pytest

from nightwright import identity as ID
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.agentic import ordering as O
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet as QT
from nightwright.agentic import split_parts as SPL
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import idea_actions as IA

from test_agentic_e2e import run_cli
from test_agentic_idea_campaign import add_idea_campaign, capture, env  # noqa: F401

pytestmark = pytest.mark.fast


class World:
    def __init__(self, cfg, repo, monkeypatch):
        self.cfg, self.repo, self.mp, self.n = cfg, repo, monkeypatch, 700

    def idea(self, text, *after):
        """`(idea id, campaign id)` of a queued idea."""
        iid = capture(self.cfg, text)
        return iid, self.queue(iid, *after)

    def queue(self, iid, *after):
        return add_idea_campaign(self.cfg, self.mp, iid,
                                 *(x for ref in after for x in ("--after", ref)))

    def spec(self, iid, *lines, status="done"):
        self.n += 1
        sid = f"SPEC-{self.n:04d}"
        text = "\n".join(lines) or "None."
        path = self.repo / f"docs/specs/{self.n:04d}-t.md"
        path.write_text(f"---\nid: {sid}\ntitle: t\nstatus: {status}\nsource_idea: {iid}\n---\n\n"
                        f"## Split remainders\n\n{text}\n")
        return sid

    def state(self, cid, to, **kw):
        S.write_state(self.cfg, cid, {**S.read_state(self.cfg, cid), "state": to, **kw})

    def built(self, text, *lines):
        """`(idea id, spec id, campaign id)` of a merged idea whose spec has the split `lines`."""
        iid, cid = self.idea(text)
        sid = self.spec(iid, *lines)
        self.state(cid, "MERGED", spec_id=sid)
        return iid, sid, cid

    def prop(self, iid, key, value):
        OW.set_property(self.cfg, Q._idea_task(self.cfg, iid), key, value)
        ORG.invalidate_tasks_cache()

    def why(self, cid):
        ready, blocked = Q.backlog_readiness(self.cfg, S.read_state(self.cfg, cid))
        assert ready is not bool(blocked)
        return blocked


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    return World(*env, monkeypatch)


def test_a_waiter_is_held_by_a_filed_part_until_it_is_built(world):
    part, pc = world.idea("The part")
    a, sid, _ = world.built("Parent", f"- {part} — The part — the rest")
    _w, wc = world.idea("Waiter", a)
    want = (f"waiting on {part} (after: {a} / {sid} is built; waiting on its split-off part "
            f"{part}, campaign {pc} is QUEUED)")
    assert world.why(wc) == [want]
    assert Q.waiting_on_ids([want]) == [part]
    live = QT.Ctx(world.cfg, "conductor").live_specs
    assert QT.dependency_wait([want], live, S.read_state(world.cfg, wc)["project"])
    assert IA.wait_line({"ref": a, "kind": "idea"}, want) == (
        f"Waits for {a}: its split-off part {part} is not finished.")
    ps = world.spec(part, status="accepted")
    world.state(pc, "GATING", spec_id=ps)
    assert f"{part} / {ps}, campaign {pc} is GATING" in world.why(wc)[0]
    world.state(pc, "MERGED")
    assert world.why(wc) == []


def test_a_person_can_release_the_wait(world):
    part, _pc = world.idea("The part")
    a, _sid, _ = world.built("Parent", f"- {part} — The part — the rest")
    _w, wc = world.idea("Waiter", a)
    assert world.why(wc)
    r = run_cli(world.cfg, world.mp, ["queue", "after", wc, "--remove", a, "--yes"])
    assert r.exit_code == 0 and world.why(wc) == []


def test_spec_and_campaign_ids_name_only_that_work(world):
    part, _pc = world.idea("The part")
    _a, sid, cid = world.built("Parent", f"- {part} — The part — the rest")
    assert world.why(world.idea("By spec", sid)[1]) == []
    assert world.why(world.idea("By campaign", cid)[1]) == []


def test_the_parts_themselves_are_not_held_by_each_other(world):
    one, two, sub = (capture(world.cfg, t) for t in ("One", "Two", "Sub"))
    a, _sid, _ = world.built("Parent", f"- {one} — One — x", f"- {two} — Two — x (needs: One)")
    c1, c2 = world.queue(one, a), world.queue(two, a, one)
    assert world.why(c1) == []
    assert world.why(c2) == [f"waiting on {one} (after: campaign {c1} is QUEUED)"]
    # a part of a part is one of the family too, and holds what waits for the whole idea
    world.state(c1, "MERGED", spec_id=world.spec(one, f"- {sub} — Sub — x"))
    cs = world.queue(sub, a)
    assert world.why(cs) == []
    assert any(w.startswith(f"waiting on {sub} (") for w in world.why(world.idea("W", a)[1]))
    links = ID.Index(world.cfg)
    assert {w["ref"]: w["met"] for w in links.of_campaign(S.read_state(world.cfg, cs))["waits"]} \
        == {a: True}


@pytest.mark.parametrize("queued", [True, False])
def test_a_part_that_waits_for_the_waiter_does_not_hold_it(world, queued):
    part, mid = capture(world.cfg, "The part"), capture(world.cfg, "Between")
    a, _sid, _ = world.built("Parent", f"- {part} — The part — x")
    w, wc = world.idea("Waiter", a)
    if queued:
        world.queue(mid, w)
        world.queue(part, mid)
    else:                                   # not queued yet: the ideas' own `:AFTER:` counts
        world.prop(mid, "AFTER", w)
        world.prop(part, "AFTER", mid)
    assert world.why(wc) == []
    assert world.why(world.idea("Another", a)[1])


def test_two_splits_that_wait_across_each_other_do_not_lock(world):
    p, q = capture(world.cfg, "P"), capture(world.cfg, "Q")
    a, _s, _ = world.built("A", f"- {p} — P — x")
    b, _s, _ = world.built("B", f"- {q} — Q — x")
    w1, c1 = world.idea("W1", a)
    w2, c2 = world.idea("W2", b)
    world.queue(p, w2)
    world.queue(q, w1)
    assert world.why(c1) == [] and world.why(c2) == []


def test_lines_that_do_not_hold(world):
    dropped, closed, gone = (capture(world.cfg, t) for t in ("Dropped", "Late", "Gone"))
    task = Q._idea_task(world.cfg, dropped)
    OW.set_state(world.cfg, task, "DROPPED")
    ORG.invalidate_tasks_cache()
    done = world.spec(closed)
    a, sid, _ = world.built(
        "Parent", "- dropped: not needed — Old", f"- deferred: {gone} — later",
        f"- {dropped} — Dropped — x", f"- {closed} — Late — x", f"- {done} — Tracked",
        "- Nobody filed this — x", "- IDEA-9999 — Unknown idea — x")
    _w, wc = world.idea("Waiter", a)
    assert world.why(wc) == []
    st = S.read_state(world.cfg, wc)
    want = (f"not waiting for 2 split-off part(s) of {a} / {sid} that no open idea or spec "
            "tracks: Nobody filed this; IDEA-9999 / Unknown idea")
    assert SPL.notices(world.cfg, st) == [want]
    for _ in range(2):
        Q._record_backlog(world.cfg, st, *Q.backlog_readiness(world.cfg, st))
    notes = [e["text"] for e in S.read_ledger(world.cfg, wc, types=["note"])]
    assert notes.count(want) == 1
    r = run_cli(world.cfg, world.mp, ["queue", "add", capture(world.cfg, "New"), "--after", a])
    assert "not waiting for 2 split-off part(s)" in " ".join(r.output.split())


def test_an_unstamped_line_is_found_by_the_marker_on_its_idea(world):
    part = capture(world.cfg, "Some heading")
    a, sid, _ = world.built("Parent", "- The Part — the rest")
    _w, wc = world.idea("Waiter", a)
    assert world.why(wc) == []
    world.prop(part, "REMAINDER", f"{sid} the part")
    assert world.why(wc) == [f"waiting on {part} (after: {a} / {sid} is built; waiting on its "
                             f"split-off part {part}, which has no campaign)"]
    live = QT.Ctx(world.cfg, "conductor").live_specs
    assert not QT.dependency_wait(world.why(wc), live, "Meta-Tools")    # the conductor is woken


def test_a_part_folded_into_another_idea_waits_for_that_idea(world):
    twin, other = capture(world.cfg, "The twin"), world.idea("The other")
    a, sid, _ = world.built("Parent", f"- {twin} — The twin — x")
    world.prop(twin, "FOLDED_INTO", other[0])
    _w, wc = world.idea("Waiter", a)
    assert world.why(wc) == [
        f"waiting on {other[0]} (after: {a} / {sid} is built; waiting on its split-off part "
        f"{other[0]}, campaign {other[1]} is QUEUED)"]
    world.state(other[1], "MERGED")
    assert world.why(wc) == []


def test_an_abandoned_part_is_no_ordinary_wait(world):
    part, pc = world.idea("The part")
    a, sid, _ = world.built("Parent", f"- {part} — The part — x")
    world.state(pc, "ABANDONED")
    why = world.why(world.idea("Waiter", a)[1])
    assert why == [f"after {a} / {sid}: its split-off part {part}: campaign {pc} abandoned"]
    assert not QT._benign(why[0])


def test_a_part_tracked_by_a_spec_holds_until_it_is_done(world):
    child = world.spec("none", status="accepted")
    a, sid, _ = world.built("Parent", f"- {child} — The part")
    _w, wc = world.idea("Waiter", a)
    assert world.why(wc) == [f"waiting on {child} (after: {a} / {sid} is built; waiting on its "
                             f"split-off part {child}, which has no campaign)"]
    path = next(world.repo.glob(f"docs/specs/{child[5:]}-*.md"))
    path.write_text(path.read_text().replace("status: accepted", "status: done"))
    assert world.why(wc) == []


# ---- SPEC-0845: the resolver's ideas carry what the wait rules read -----------------------------

@pytest.mark.parametrize("marked", [True, False])
@pytest.mark.parametrize("direct", [False, True])
def test_the_resolver_reads_a_passed_checks_idea(world, caplog, marked, direct):
    _holder, hc = world.idea("Holder of the check")
    part = capture(world.cfg, "The part",
                   origin=f"postmerge-check {hc} k1" if marked else None)
    # without a passed record the wait rules never read the origin
    world.state(hc, "QUEUED", deferrals=[{"idea_id": part, "key": "k1", "passed": True}])
    a, _sid, _ = world.built("Parent", f"- {part} — The part — the rest")
    _w, wc = world.idea("Waiter", part if direct else a)
    state = S.read_state(world.cfg, wc)
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        record = ID.Index(world.cfg).of_campaign(state)
        listed = ID.records_for(world.cfg, [{"campaign": wc}])
    assert not [r for r in caplog.records if r.name == ID.__name__]
    assert listed == [record]
    (wait,) = record["waits"]
    assert wait["ref"] == (part if direct else a) and wait["met"] is marked
    assert wait.get("open_parts") == (None if marked or direct else [part])
    assert bool(world.why(wc)) is not marked


def test_the_resolvers_heading_is_the_parsed_tasks(world):
    capture(world.cfg, "First")                     # the file and its `#+TODO:` line
    with open(world.cfg["org_ideas_file"], "a") as fh:
        fh.write("\n* IDEA [#A] A heading with [brackets] and more   :alpha:beta:\n"
                 ":PROPERTIES:\n:ID: IDEA-900\n:END:\n")
    ORG.invalidate_tasks_cache()
    (head,) = ID.Index(world.cfg).ideas["IDEA-900"]
    assert head.heading == Q._idea_task(world.cfg, "IDEA-900").heading
    assert head.heading == "A heading with [brackets] and more"


FILES = "order suggestion 0a1b2c3d4e5f: W and P change the same files: src/a.py"


def _by(world, cid, **kw):
    """Give the campaign's one `after` entry this provenance; its state."""
    st = S.read_state(world.cfg, cid)
    entry = {**st["after"][0], "for_human": False, **kw}
    world.state(cid, st["state"], after=[entry])
    return S.read_state(world.cfg, cid)


@pytest.mark.parametrize("prov, held", [
    ({"by": "ordering", "why": FILES}, False),
    ({"by": "ordering", "why": "order suggestion 0a1b2c3d4e5f: W names a.py, which P adds"}, True),
    ({"by": "steward:P", "why": FILES}, True),
    ({"by": "ordering", "why": FILES, "for_human": True}, True),
])
def test_a_wait_for_shared_files_alone_ends_at_the_merge(world, prov, held):
    part, _pc = world.idea("The part")
    a, ac = world.idea("Parent")
    _w, wc = world.idea("Waiter", a)
    st = _by(world, wc, **prov)
    assert world.why(wc)                            # not merged: every wait holds
    lines = f"## Split remainders\n\n- {part} — The part — the rest\n"
    unmerged = SPL.waited(world.cfg, st, Q.after_entries(st)[0],
                          lambda at, kind, ref: ("SPEC-0899", lines, {}) if ref == a else None)
    assert unmerged == ([a, part] if held else [a])
    world.state(ac, "MERGED", spec_id=world.spec(a, f"- {part} — The part — the rest"))
    assert bool(world.why(wc)) is held
    merged = SPL.waited(world.cfg, st, Q.after_entries(st)[0], lambda *_: None)
    assert merged == ([part] if held else [])


def test_ordering_writes_the_text_that_marks_a_shared_files_wait():
    facts = {"campaigns": {c: {"id": c, "project": "P", "state": "QUEUED", "order": [n]}
                           for n, c in enumerate("XY")}}
    files = {c: ({"a.py"}, set(), set()) for c in "XY"}
    entry = facts["campaigns"]["Y"]
    found = [r for _n, r, _o in O._add_wait(facts, entry, {}, files, files)]
    assert len(found) == 1
    why = f"order suggestion x: {found[0]['reason']}"
    assert O.files_wait({"ref": "X", "by": "ordering", "why": why})
