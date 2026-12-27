"""SPEC-0607: the TUI digest tab (Textual pilot tests)."""
import datetime as dt
import json
import subprocess
import threading

import pytest

from nightwright import digest as D
from nightwright.tui import digest_model as DM
from nightwright.tui import digest_tab as DT
from test_digest_pending import _camp, _cfg, _fake_model, _runs
from test_tui_digest_model import item, payload, put
from test_tui_queue_tab import SIZE, _desk, _run, press, settle
from waits import pilot_until

pytestmark = pytest.mark.tui


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch):
    monkeypatch.setattr(DT, "POLL_S", 0.05)


def now():
    return dt.datetime.now().astimezone()


def seed(cfg, items=None, **over):
    items = items if items is not None else [item("a"), item("b", "fyi"), item("c", "fyi")]
    p = payload(items, generated=now(), **over)
    put(cfg, p)
    return p


def view(app):
    return app.query_one("#digest-view", DT.DigestView)


def text(app, name):
    return str(app.query_one(f"#digest-{name}").render())


def keys(app):
    return [r.key for r in view(app).rows]


async def wait(app, pilot, cond, what="condition"):
    if not await pilot_until(pilot, cond):
        raise AssertionError(f"timed out waiting for {what}")
    await settle(app, pilot, 1)


class Gate:
    """A callable that blocks until released: holds `r` / `R` mid-flight."""

    def __init__(self, fn):
        self.fn, self.calls, self.release, self.entered = fn, 0, threading.Event(), threading.Event()

    def __call__(self, *a, **kw):
        self.calls += 1
        self.entered.set()
        assert self.release.wait(30)
        return self.fn(*a, **kw)


# --- plumbing (AC1) -----------------------------------------------------------------------

def test_number_key_click_and_tab_option_open_the_digest_tab(tmp_path):
    from textual.widgets import Tabs
    from nightwright.cli import cli
    from nightwright.tui.campaign_detail import CampaignDetail
    cfg = _cfg(tmp_path)
    cid = _camp(cfg, "SPEC-0010-20261101-bbbb", reason="main_not_on_base")
    seed(cfg)
    assert "digest" in next(p for p in cli.commands["tui"].params if p.name == "tab").type.choices

    async def drive(app, how):
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            tabs = app.query_one("#tabs")
            if how == "key":
                await pilot.press("6")
            elif how == "click":
                tab = next(t for t in tabs.query_one(Tabs).query("Tab") if "digest" in str(t.label))
                await pilot.click(tab)
            await settle(app, pilot)
            assert tabs.active == "tab-digest" and app.focused is view(app).table
            assert keys(app) == ["a", "b", "c"]

    for how in ("kwarg", "key", "click"):
        _run(drive(_desk(cfg, tab="digest") if how == "kwarg" else _desk(cfg), how))

    app = _desk(cfg, tab="digest")

    async def switch():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            tabs = app.query_one("#tabs")
            for key, tab in (("1", "tab-ideas"), ("2", "tab-hub"), ("3", "tab-queue"),
                             ("4", "tab-mailbox"), ("5", "tab-events"), ("6", "tab-digest")):
                await pilot.press(key)
                await settle(app, pilot)
                assert tabs.active == tab
            await pilot.press("3")
            await settle(app, pilot)
            app.open_campaign_detail(cid)
            await wait(app, pilot, lambda: isinstance(app.screen, CampaignDetail), "detail")
            await pilot.press("6")
            await settle(app, pilot)
            assert isinstance(app.screen, CampaignDetail) and tabs.active == "tab-queue"

    _run(switch())


# --- rendering (AC2, AC3) -----------------------------------------------------------------

def test_cached_digest_renders_header_rows_and_panels(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    p = seed(cfg, [item("n1", age=100, title="[red]boom[/red]"), item("f1", "fyi", age=7)],
             clocked=[{"spec_id": "SPEC-0123", "hours": 2.5}],
             errors=[{"source": "hub", "error": "hub down"}])
    put(cfg, {"text": "Short summary.", "generated_at": now().isoformat(),
              "fingerprint": "other", "model": "m"}, "prose")
    ages = [0]
    monkeypatch.setattr(DM, "payload_age", lambda pl, n=None: ages[0])
    loads = []
    real = DM.load_snapshot
    monkeypatch.setattr(DM, "load_snapshot", lambda *a, **k: loads.append(1) or real(*a, **k))
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            v = view(app)
            head = text(app, "header")
            assert "generated 0s ago" in head and "needs you 1 · fyi 1" in head
            assert "next: nw show n1" in head and "stale" not in head
            assert keys(app) == ["n1", "f1"]
            assert [str(v.table.get_row_at(i)[0]) for i in range(2)] == ["needs_you", "fyi"]
            assert str(v.table.get_row_at(0)[2]) == "[red]boom[/red]"       # literal, not markup
            assert [str(v.table.get_row_at(i)[3]) for i in range(2)] == ["1m", "7s"]
            assert "detail n1" in text(app, "item") and "$ nw show n1" in text(app, "item")
            await press(app, pilot, ["j"])
            assert "detail f1" in text(app, "item") and "$ nw show f1" in text(app, "item")
            assert "SPEC-0123  2.5h" in text(app, "notes") and "hub: hub down" in text(app, "notes")
            summary = text(app, "summary")
            assert "Short summary." in summary and "stale: facts changed since" in summary
            # the age advances on a poll tick with no file read: header, stale mark, age column
            n = len(loads)
            ages[0] = DM.STALE_S + 60
            assert await pilot_until(pilot, lambda: "stale" in text(app, "header"))
            assert "1h ago" in text(app, "header")
            assert [str(v.table.get_row_at(i)[3]) for i in range(2)] == ["1h", "1h"]
            assert len(loads) == n

    _run(drive())


def test_empty_states(tmp_path):
    cfg = _cfg(tmp_path)

    async def drive(app, expect):
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            assert expect in text(app, "status")
            assert keys(app) == [] and app.focused is view(app).table

    _run(drive(_desk(cfg, tab="digest"), "no digest cached yet - press r to compute"))
    path = D.cache_path(cfg, "last", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    for body in ("{broken", json.dumps({"schema": "other.v1"})):
        path.write_text(body)
        _run(drive(_desk(cfg, tab="digest"), "digest cache unreadable - press r to rebuild"))
    seed(cfg, [])
    _run(drive(_desk(cfg, tab="digest"), "nothing pending"))


# --- r (AC4) ------------------------------------------------------------------------------

def test_r_refreshes_writes_cache_and_ignores_reentry(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _camp(cfg, "SPEC-0010-20261101-bbbb", reason="main_not_on_base")
    gate = Gate(D.build)
    monkeypatch.setattr(D, "build", gate)
    loads = []
    real = DM.load_snapshot
    monkeypatch.setattr(DM, "load_snapshot", lambda *a, **k: loads.append(1) or real(*a, **k))
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            assert "press r to compute" in text(app, "status")
            await pilot.press("r")
            assert await pilot_until(pilot, gate.entered.is_set)
            assert "computing" in text(app, "status")
            await pilot.press("r")
            await pilot.press("r")
            gate.release.set()
            await wait(app, pilot, lambda: keys(app) == ["campaign:SPEC-0010-20261101-bbbb"], "rows")
            await pilot.pause(0.2)
            assert gate.calls == 1
            assert "refreshed" in text(app, "status")
            assert D.cache_path(cfg, "last", None).exists()
            assert json.loads(D.cache_path(cfg, "last", None).read_text())["prose"] is None
            # the painted signature is the post-write one: the polls that follow read nothing
            n = len(loads)
            await pilot.pause(0.3)
            assert len(loads) == n

    _run(drive())


def test_r_error_keeps_old_snapshot(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    seed(cfg)

    def boom(*a, **k):
        raise RuntimeError("hub exploded")

    monkeypatch.setattr(D, "build", boom)
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            await press(app, pilot, ["r"])
            await settle(app, pilot)
            assert "refresh failed: hub exploded" in text(app, "status")
            assert keys(app) == ["a", "b", "c"] and app.focused is view(app).table
            await press(app, pilot, ["r"])                  # not stuck busy: it can be retried
            await settle(app, pilot)
            assert "refresh failed" in text(app, "status")

    _run(drive())


# --- R (AC5) ------------------------------------------------------------------------------

def test_R_generates_prose_once_and_failure_keeps_old(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    model = tmp_path / "m"
    model.mkdir()
    argv, log = _fake_model(model)
    cfg["digest"] = {"prose": {"command": argv}}
    seed(cfg)
    last_before = D.cache_path(cfg, "last", None).read_bytes()
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            assert "R writes one" in text(app, "summary")
            await press(app, pilot, ["R"])
            await wait(app, pilot, lambda: "Two things need you." in text(app, "summary"), "prose")
            assert _runs(log) == 1 and "summarised" in text(app, "status")
            assert "stale" not in text(app, "summary")
            assert keys(app) == ["a", "b", "c"]
            assert D.cache_path(cfg, "last", None).read_bytes() == last_before
            assert D.cache_path(cfg, "prose", None).exists()
            await pilot.pause(0.3)
            assert _runs(log) == 1                          # the poll did not re-run the model
            bad, _ = _fake_model(model, fail=True)
            cfg["digest"] = {"prose": {"command": bad}}
            await press(app, pilot, ["R"])
            await wait(app, pilot, lambda: "summarise failed" in text(app, "status"), "failure")
            assert "Two things need you." in text(app, "summary")
            assert "prose: model command failed" in text(app, "notes")
            assert D.cache_path(cfg, "last", None).read_bytes() == last_before

    _run(drive())


def test_R_needs_a_snapshot_and_r_and_R_do_not_overlap(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    runs = Gate(lambda argv, prompt, timeout: "gated summary")
    monkeypatch.setattr(D, "_run_model", runs)
    builds = []
    real = D.build
    monkeypatch.setattr(D, "build", lambda c, **k: builds.append(1) or real(c, **k))
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            await press(app, pilot, ["R"])                  # no snapshot yet
            assert "press r first" in text(app, "status") and runs.calls == 0
            seed(cfg)
            await wait(app, pilot, lambda: keys(app) == ["a", "b", "c"], "outside write")
            await pilot.press("R")
            assert await pilot_until(pilot, runs.entered.is_set)
            assert "summarising" in text(app, "status")
            await pilot.press("R")
            await pilot.press("r")                          # ignored while R runs
            runs.release.set()
            await wait(app, pilot, lambda: "gated summary" in text(app, "summary"), "prose")
            assert runs.calls == 1 and builds == []

    _run(drive())


# --- never on repaint (AC6) ---------------------------------------------------------------

def test_repaint_paths_never_build_or_call_the_model(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    seed(cfg)

    def forbidden(*a, **k):
        raise AssertionError("forbidden call on a repaint path")

    for obj, name in ((D, "build"), (D, "write_last"), (D, "_run_model"), (subprocess, "run")):
        monkeypatch.setattr(obj, name, forbidden)
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            assert keys(app) == ["a", "b", "c"]
            await pilot.pause(0.2)                          # polls
            await pilot.resize_terminal(120, 30)
            await settle(app, pilot)
            for key in ("1", "6", "3", "6"):
                await pilot.press(key)
                await settle(app, pilot)
            seed(cfg, [item("z")])                          # an outside write
            await wait(app, pilot, lambda: keys(app) == ["z"], "outside write")
            assert "failed" not in text(app, "status")

    _run(drive())


# --- polling (AC7, AC8) -------------------------------------------------------------------

def test_outside_write_appears_within_a_poll_and_keeps_the_cursor(tmp_path):
    cfg = _cfg(tmp_path)
    seed(cfg)
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            await press(app, pilot, ["j", "j"])
            assert view(app).current_key() == "c"
            seed(cfg, [item("new"), item("a"), item("b", "fyi"), item("c", "fyi")])
            await wait(app, pilot, lambda: len(keys(app)) == 4, "outside write")
            assert keys(app) == ["new", "a", "b", "c"] and view(app).current_key() == "c"
            assert "detail c" in text(app, "item")
            put(cfg, {"text": "from outside", "generated_at": now().isoformat(),
                      "fingerprint": "x", "model": "m"}, "prose")
            await wait(app, pilot, lambda: "from outside" in text(app, "summary"), "prose write")
            assert view(app).current_key() == "c"

    _run(drive())


def test_unchanged_signature_reads_nothing(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    seed(cfg)
    loads = []
    real = DM.load_snapshot
    monkeypatch.setattr(DM, "load_snapshot", lambda *a, **k: loads.append(1) or real(*a, **k))
    sigs = []
    real_sig = DM.digest_signature
    monkeypatch.setattr(DM, "digest_signature", lambda c: sigs.append(1) or real_sig(c))
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            assert loads == [1]
            n = len(sigs)
            assert await pilot_until(pilot, lambda: len(sigs) > n + 3)      # it kept polling
            assert loads == [1]

    _run(drive())


def test_timer_pauses_when_the_tab_is_left(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    seed(cfg)
    app = _desk(cfg, tab="digest")
    calls = []

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            monkeypatch.setattr(DM, "digest_signature", lambda c: calls.append(1) or ())
            assert await pilot_until(pilot, lambda: calls)
            await pilot.press("1")
            await settle(app, pilot)
            calls.clear()
            await pilot.pause(0.3)
            assert not calls
            await pilot.press("6")
            assert await pilot_until(pilot, lambda: calls)

    _run(drive())


# --- enter and the cursor keys (AC9) ------------------------------------------------------

def test_enter_opens_campaign_only_for_a_campaign_row(tmp_path):
    from nightwright.tui.campaign_detail import CampaignDetail
    from nightwright.tui.campaign_detail import OpenCampaign
    cfg = _cfg(tmp_path)
    cid = _camp(cfg, "SPEC-0010-20261101-bbbb", reason="main_not_on_base")
    seed(cfg, [item("x", campaign=None), item("y", campaign=cid)])
    app = _desk(cfg, tab="digest")
    posted = []

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            v = view(app)
            real = v.post_message
            v.post_message = lambda m: (posted.append(m) if isinstance(m, OpenCampaign) else 0) or real(m)
            assert v.current_key() == "x"
            await press(app, pilot, ["enter"])
            await settle(app, pilot)
            assert posted == [] and not isinstance(app.screen, CampaignDetail)
            assert app.focused is v.table
            await press(app, pilot, ["j"])
            assert v.current_key() == "y"
            await press(app, pilot, ["k"])
            assert v.current_key() == "x"
            await press(app, pilot, ["j", "enter"])
            await wait(app, pilot, lambda: isinstance(app.screen, CampaignDetail), "detail")
            assert [m.campaign_id for m in posted] == [cid] and app.screen.campaign_id == cid

    _run(drive())


# --- writes (AC4, AC5) --------------------------------------------------------------------

def _tree(root, skip):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not any(s in p.parents or s == p for s in skip):
            st = p.stat()
            out[str(p)] = (st.st_mtime_ns, st.st_size)
    return out


def test_tab_writes_only_digest_cache_files(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "SPEC-0010-20261101-bbbb", reason="main_not_on_base")
    model = tmp_path / "m"
    model.mkdir()
    argv, log = _fake_model(model)
    cfg["digest"] = {"prose": {"command": argv}}
    skip = [model, tmp_path / "cache" / "digest"]
    before = _tree(tmp_path, skip)
    app = _desk(cfg, tab="digest")

    async def drive():
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            await press(app, pilot, ["r"])
            await wait(app, pilot, lambda: keys(app) != [], "refresh")
            await press(app, pilot, ["R"])
            await wait(app, pilot, lambda: "Two things need you." in text(app, "summary"), "prose")

    _run(drive())
    # SPEC-0693: naming the items may write the derived link map and project colors
    derived = ("identity-links.json", "identity-unmerged.json", "project-colors.json",
               "project-colors.json.lock")
    after = {k: v for k, v in _tree(tmp_path, skip).items() if not str(k).endswith(derived)}
    assert after == {k: v for k, v in before.items() if not str(k).endswith(derived)}
    digest_dir = D.cache_path(cfg, "last", None).parent
    assert sorted(f.name for f in digest_dir.iterdir()) == ["last.all.json", "prose.all.json"]
    assert _runs(log) == 1
