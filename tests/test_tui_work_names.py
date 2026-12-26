"""SPEC-0693: every TUI table row names project, idea and spec, at 80 and 160 columns."""
import asyncio
import io
import json

import pytest
from rich.console import Console
from textual.widgets import DataTable, Tree

from test_tui_queue_tab import spy_titles
from test_work_names_messages import BOTH, IDEA_ONLY, SPEC_ONLY, _esc, store  # noqa: F401
from nightwright import digest as D
from nightwright.agentic import events as E
from nightwright.agentic import mailbox as M
from nightwright.tui import agentic_model as AM
from nightwright.tui import campaign_overview as CO

pytestmark = pytest.mark.tui

WANT = {BOTH: ("Meta-Tools", "IDEA-1630", "SPEC-0655"),
        IDEA_ONLY: ("comfort-assistant", "IDEA-1132", "no spec yet"),
        SPEC_ONLY: ("Meta-Tools", "no idea", "SPEC-0492")}


def _seed(cfg):
    for cid in WANT:
        E.append(cfg, "parked", campaign=cid, by="queue",
                 data={"reason": "why", "detail": "d", "resume_to": "QUEUED"})
        M.send(cfg, to="human", frm="conductor", text="look", campaign=cid)
    items = [{"kind": "parked_campaign", "key": f"campaign:{c}", "title": "parked", "detail": "d",
              "class": "needs_you", "ref": {"campaign": c}, "age_s": 1, "command": "x"}
             for c in WANT]
    D.write_last(cfg, {"schema": D.SCHEMA, "generated_at": "2026-12-20T10:00:00+00:00",
                       "project": None, "fingerprint": "f", "needs_you": items, "fyi": [], "next_action": None,
                       "clocked": [], "errors": []})


def _rows(table):
    return [" ".join(getattr(c, "plain", str(c)) for c in table.get_row_at(i))
            for i in range(table.row_count)]


def _check(table, column, width):
    """Each campaign has a row with its project and both parts, inside the screen."""
    rows = _rows(table)
    for cid, parts in WANT.items():
        short = cid.split("-", 2)[2]
        found = [r for r in rows if short in r and all(p in r for p in parts)]
        assert found, (cid, rows)
    edge = sum(c.get_render_width(table) for c in table.ordered_columns[:column + 1])
    assert edge <= table.size.width, (edge, table.size.width, width)


async def _settle(app, pilot):
    for _ in range(3):
        await pilot.pause(0.1)
        await asyncio.wait_for(app.workers.wait_for_complete(), 20)
    await pilot.pause(0.1)


@pytest.mark.parametrize("width", [80, 160])
def test_tables_name_their_work(store, width):                     # noqa: F811
    from nightwright.tui.app import IdeaDesk
    store.cfg["cache_dir"] = store.cfg["data_dir"] + "/c"
    _seed(store.cfg)
    _esc(store)
    app = IdeaDesk(store.cfg)

    async def drive():
        async with app.run_test(size=(width, 50)) as pilot:
            await pilot.press("3")
            await _settle(app, pilot)
            _check(app.query_one("#queue", DataTable), 1, width)

            await pilot.press("5")
            await _settle(app, pilot)
            from nightwright.tui.events_tab import EventsView
            _check(app.query_one(EventsView).table, 3, width)

            await pilot.press("4")
            await _settle(app, pilot)
            from nightwright.tui.mailbox_tab import MailboxView
            mail = app.query_one(MailboxView)
            esc = _rows(mail.esc_table)
            assert all(p in esc[0] for p in WANT[BOTH]), esc
            mail.inbox, mail.root = "human", None
            mail.reload()
            await _settle(app, pilot)
            _check(mail.threads_table, 2, width)

            await pilot.press("6")
            await _settle(app, pilot)
            from nightwright.tui.digest_tab import DigestView
            text = " ".join(_rows(app.query_one(DigestView).table))
            for parts in WANT.values():
                assert all(p in text for p in parts), (parts, app.query_one(DigestView).snapshot, text)

    asyncio.run(drive())


def test_header_and_send_picker(store):                            # noqa: F811
    from nightwright.agentic import store as S
    head = "\n".join(t.plain for t in AM.header_lines(store.cfg, S.read_state(store.cfg, BOTH)))
    assert all(p in head for p in WANT[BOTH])
    buf = io.StringIO()
    Console(file=buf, width=80).print(CO.overview(AM.load_detail(store.cfg, BOTH)))
    assert all(p in buf.getvalue() for p in WANT[BOTH]), buf.getvalue()
    labels = AM.campaign_choices(store.cfg)
    assert labels[f"{IDEA_ONLY}  comfort-assistant IDEA-1132 / no spec yet"] == IDEA_ONLY


@pytest.mark.parametrize("width", [80, 160])
def test_ideas_show_their_spec_and_project(store, width):          # noqa: F811
    from nightwright.tui.app import IdeaDesk
    app = IdeaDesk(store.cfg)

    async def drive():
        async with app.run_test(size=(width, 50)) as pilot:
            await _settle(app, pilot)
            labels = []
            for tree in app.screen.query(Tree):
                stack = [tree.root]
                while stack:
                    node = stack.pop()
                    labels.append(node.label.plain)
                    stack += list(node.children)
            line = next(x for x in labels if "IDEA-1132" in x)
            assert "no spec yet" in line and "comfort-assistant" in line, labels

    asyncio.run(drive())


def test_escalations_of_idea_only_and_spec_only_work(store):      # noqa: F811
    from nightwright.tui.app import IdeaDesk
    from nightwright.tui.mailbox_tab import MailboxView
    for n, cid in enumerate((IDEA_ONLY, SPEC_ONLY), 1):
        _esc(store, n, campaign=cid, project=WANT[cid][0],
             spec_id="SPEC-0492" if cid == SPEC_ONLY else None)
    app = IdeaDesk(store.cfg)

    async def drive():
        async with app.run_test(size=(80, 50)) as pilot:
            await pilot.press("4")
            await _settle(app, pilot)
            mail = app.query_one(MailboxView)
            _check_rows(_rows(mail.esc_table), (IDEA_ONLY, SPEC_ONLY))

    asyncio.run(drive())


def _check_rows(rows, cids):
    for cid in cids:
        assert [r for r in rows if cid in r and all(p in r for p in WANT[cid])], (cid, rows)


@pytest.mark.parametrize("width", [80, 160])
def test_panes_and_send_confirm(store, monkeypatch, width):       # noqa: F811
    from nightwright.tui.app import IdeaDesk
    from nightwright.tui.events_tab import EventsView
    from nightwright.tui.mailbox_tab import MailboxView
    M.send(store.cfg, to="human", frm="conductor", text="look", campaign=BOTH)
    _esc(store)
    monkeypatch.setattr(E, "watchdog_checks",
                        lambda cfg, *a, **k: [("k", "campaign_silent", BOTH, {"for_s": 1})])
    app = IdeaDesk(store.cfg)
    titles = []
    # the picker opens on "(none)": step down to the campaign with both numbers
    down = ["j"] * (list(AM.campaign_choices(store.cfg).values()).index(BOTH) + 1)

    async def drive():
        async with app.run_test(size=(width, 50)) as pilot:
            await pilot.press("5")
            await _settle(app, pilot)
            panel = str(app.query_one(EventsView).query_one("#events-conditions").render())
            assert f"{BOTH} (Meta-Tools IDEA-1630 / SPEC-0655)" in " ".join(panel.split()), panel

            await pilot.press("4")
            await _settle(app, pilot)
            mail = app.query_one(MailboxView)
            assert all(p in mail.pane_text.plain for p in WANT[BOTH]), mail.pane_text.plain
            mail.esc_table.focus()
            await _settle(app, pilot)
            assert all(p in mail.pane_text.plain for p in WANT[BOTH]), mail.pane_text.plain

            mail.threads_table.focus()
            with spy_titles() as seen:
                for key in ["n", "enter", "enter", *down, "enter", *"hi", "ctrl+s"]:
                    await pilot.press(key)
                    await pilot.pause(0.1)
                await pilot.pause(0.3)
                titles.extend(seen)
                await pilot.press("escape")

    asyncio.run(drive())
    confirm = [t for t, _ in titles if str(t).startswith("send ")]
    assert confirm and all(p in confirm[-1] for p in WANT[BOTH]), titles


@pytest.mark.parametrize("width", [80, 160])
def test_one_project_view_leaves_the_tag_out(store, width):       # noqa: F811
    from nightwright.tui.app import IdeaDesk
    app = IdeaDesk(store.cfg, filters={"project": "comfort-assistant"})

    async def drive():
        async with app.run_test(size=(width, 50)) as pilot:
            await _settle(app, pilot)
            labels = []
            for tree in app.screen.query(Tree):
                stack = [tree.root]
                while stack:
                    node = stack.pop()
                    labels.append(node.label.plain)
                    stack += list(node.children)
            line = next(x for x in labels if "IDEA-1132" in x)
            assert "no spec yet" in line and "comfort-assistant" not in line, labels

    asyncio.run(drive())
