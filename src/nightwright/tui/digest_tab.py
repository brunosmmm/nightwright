"""Digest tab widgets (SPEC-0607): the cached `nw.digest.v1` over `digest_model`.

A cache reader. Opening the tab, the poll timer, resizes and tab switches only `stat()` the two
cache files and, when one changed, read them; they never call `digest.build`, `write_last` or
the model. Those are reachable only from the `r` (facts) and `R` (prose) actions below.
"""
import asyncio
import datetime as dt

from rich.markup import escape
from rich.text import Text

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import DataTable, Static

from .. import report as R
from .. import worknames as WN
from . import digest_model as DM
from .campaign_detail import OpenCampaign

POLL_S = 2.0
_FIXED_COST = 34       # class + kind + age columns and padding
NO_CACHE = "no digest cached yet - press r to compute"
NOTHING = "nothing pending"
UNREADABLE = "digest cache unreadable - press r to rebuild"


class DigestTable(DataTable):
    """The focused widget of the tab: its bindings shadow the desk's."""

    BINDINGS = [
        Binding("j", "cursor_down", "down", show=False),
        Binding("k", "cursor_up", "up", show=False),
        Binding("r", "refresh_facts", "refresh"),
        Binding("R", "generate_prose", "summarise"),
        Binding("enter", "open", "open", show=False),
    ]

    def __init__(self, view, **kw):
        super().__init__(cursor_type="row", zebra_stripes=False, **kw)
        self.view = view

    def action_refresh_facts(self) -> None:
        self.view.start_refresh()

    def action_generate_prose(self) -> None:
        self.view.start_prose()

    def action_open(self) -> None:
        self.view.open_selected()


class DigestView(Horizontal):
    """Header + item table + status line on the left, three panels on the right."""

    DEFAULT_CSS = """
    DigestView { height: 1fr; }
    #digest-main { width: 60%; }
    #digest-header { height: 1; padding: 0 1; }
    #digest-table { height: 1fr; }
    #digest-status { color: $text-muted; padding: 0 1; height: 1; }
    #digest-side { width: 1fr; }
    .digest-panel { height: auto; border: round $panel; padding: 0 1; margin: 0 0 0 1; }
    """

    def __init__(self, cfg, **kw):
        super().__init__(**kw)
        self.cfg = cfg
        self.snapshot: DM.Snapshot | None = None
        self.rows: list[DM.DigestRow] = []
        self._row_keys: list[str] = []
        self._ages: list[str] = []          # the age cells as painted
        self._age_col = None
        self._signature = None              # what the painted snapshot was read at
        self._loading = False
        self._busy: str | None = None       # "refresh" | "prose": r and R never overlap
        self._message = ""                  # last action result (markup), shown in the status line
        self._timer = None

    def compose(self) -> ComposeResult:
        with Vertical(id="digest-main"):
            yield Static("", id="digest-header")
            yield DigestTable(self, id="digest-table")
            yield Static("", id="digest-status")
        with VerticalScroll(id="digest-side"):
            for pid, title in (("item", "item"), ("summary", "summary"),
                               ("notes", "clocked / errors")):
                panel = Static("", id=f"digest-{pid}", classes="digest-panel")
                panel.border_title = title
                yield panel

    @property
    def table(self) -> DigestTable:
        return self.query_one("#digest-table", DigestTable)

    def on_mount(self) -> None:
        keys = self.table.add_columns("class", "kind", "title", "age")
        self._age_col = keys[3]
        self._timer = self.set_interval(POLL_S, self._poll, pause=True)

    def on_resize(self, event) -> None:
        if self.rows:
            self._repaint(keep=True)

    # --- lifecycle -----------------------------------------------------------------------

    def activate(self) -> None:
        """Focus, start the timer and look at the cache (it may have moved while away)."""
        if self._timer is not None:
            self._timer.resume()
        self.table.focus()
        self._signature = None
        self._poll()

    def deactivate(self) -> None:
        if self._timer is not None:
            self._timer.pause()

    # --- cache reads (the only paths that run on their own) ------------------------------

    def _poll(self) -> None:
        sig = DM.digest_signature(self.cfg)
        if sig != self._signature and not self._loading and not self._busy:
            self._loading = True
            self.run_worker(self._load_async(sig), name="digest-load", group="digest-load")
        else:
            self._tick()

    async def _load_async(self, sig) -> None:
        try:
            try:
                snap = await asyncio.to_thread(DM.load_snapshot, self.cfg)
            except Exception as e:  # nothing here may end the app
                self._signature = sig       # retried on the next signature change
                self._status(f"[red]digest failed: {escape(str(e) or repr(e))}[/]")
                return
            if self._busy:                  # an action finished its own paint first
                return
            self._message = ""
            self._signature = sig
            self._paint(snap, keep=True)
        except NoMatches:   # the app closed during the thread await: the widgets are gone
            return
        except Exception as e:
            self._signature = sig
            self._status(f"[red]digest failed: {escape(str(e) or repr(e))}[/]")
        finally:
            self._loading = False

    # --- painting ------------------------------------------------------------------------

    def _paint(self, snap, *, keep=False) -> None:
        self.snapshot = snap
        self._repaint(keep=keep)

    def _repaint(self, *, keep=None) -> None:
        """Rebuild everything from `self.snapshot`; `keep` (True: the row under the cursor, or a
        row key) holds the cursor on that item, or on the nearest row when it is gone."""
        table = self.table
        old_index = table.cursor_row
        key = keep if isinstance(keep, str) else (self.current_key() if keep else None)
        snap = self.snapshot
        self.rows = DM.rows(snap.payload, snap.names) if snap else []
        table.clear()
        self._row_keys, self._ages = [], []
        width = self._title_width()
        seen: dict[str, int] = {}
        for r in self.rows:
            n = seen[r.key] = seen.get(r.key, 0) + 1
            rk = r.key if n == 1 else f"{r.key}#{n}"
            age = DM.age_label(DM.row_age(r, snap.age_s if snap else None))
            style = "red" if r.cls == "needs_you" else "dim"
            title = Text(R._clip(r.title, width), style=style)
            if r.names:                     # SPEC-0693: tag and name lead, never clipped
                stacked = self.app.size.width < WN.STACK_BELOW
                name = WN.tag_and_name(r.names, stacked=stacked)
                name.append("\n" if stacked else " ")
                room = width if stacked else max(10, width - max(map(len, name.plain.split("\n"))))
                title = name + Text(R._clip(r.title, room), style=style)
            table.add_row(Text(r.cls, style=style), Text(r.kind, style=style),
                          title, Text(age), key=rk, height=None)
            self._row_keys.append(rk)
            self._ages.append(age)
        index = 0
        if key is not None:
            index = next((i for i, r in enumerate(self.rows) if r.key == key),
                         min(old_index, len(self.rows) - 1))
        index = max(0, index)
        if self.rows:
            table.move_cursor(row=index)
        self._render_header()
        self._render_item(index if self.rows else -1)
        self._render_summary()
        self._render_notes()
        self._render_status()

    def _tick(self) -> None:
        """Advance the ages from `generated_at` without a file read (header and age column)."""
        if self.snapshot is None:
            return
        try:
            self._render_header()
            for i, r in enumerate(self.rows):
                age = DM.age_label(DM.row_age(r, DM.payload_age(self.snapshot.payload)))
                if age != self._ages[i]:
                    self._ages[i] = age
                    self.table.update_cell(self._row_keys[i], self._age_col, Text(age))
            self._render_summary()
        except NoMatches:
            return

    def _title_width(self) -> int:
        return max(20, (self.table.size.width or 90) - _FIXED_COST)

    def _render_header(self) -> None:
        header = self.query_one("#digest-header", Static)
        header.update(DM.header_text(self.snapshot) if self.snapshot else Text("no digest",
                                                                               style="dim"))

    def _render_item(self, index) -> None:
        panel = self.query_one("#digest-item", Static)
        if not 0 <= index < len(self.rows):
            panel.update("")
            return
        r = self.rows[index]
        out = Text(r.detail)
        if r.command:
            out.append(f"\n$ {r.command}", style="cyan")
        panel.update(out)

    def _render_summary(self) -> None:
        panel = self.query_one("#digest-summary", Static)
        panel.update(DM.prose_text(self.snapshot) if self.snapshot
                     else Text("no summary yet - R writes one", style="dim"))

    def _render_notes(self) -> None:
        panel = self.query_one("#digest-notes", Static)
        out = Text()
        lines = ([(line, "") for line in DM.clocked_text(self.snapshot.payload)]
                 + [(line, "red") for line in DM.errors_text(self.snapshot.payload)]
                 if self.snapshot else [])
        for i, (line, style) in enumerate(lines):
            out.append(("\n" if i else "") + line, style=style)
        panel.update(out if lines else Text("none", style="dim"))

    def _status(self, markup: str) -> None:
        self.query_one("#digest-status", Static).update(markup)

    def _render_status(self) -> None:
        if self._busy:
            self._status("[yellow]" + ("computing…" if self._busy == "refresh"
                                       else "summarising…") + "[/]")
        elif self._message:
            self._status(self._message)
        elif self.snapshot is None:
            sig = self._signature
            self._status(NO_CACHE if not sig or sig[0] is None else UNREADABLE)
        elif not self.rows:
            self._status(NOTHING)
        else:
            self._status("")

    def on_data_table_row_highlighted(self, event) -> None:
        self._render_item(event.cursor_row)

    def current_key(self) -> str | None:
        i = self.table.cursor_row
        return self.rows[i].key if 0 <= i < len(self.rows) else None

    def current_row(self) -> DM.DigestRow | None:
        i = self.table.cursor_row
        return self.rows[i] if 0 <= i < len(self.rows) else None

    # --- r: refresh the facts ------------------------------------------------------------

    def start_refresh(self) -> None:
        if self._busy:                      # r and R never overlap; the status line says which
            return
        self._busy = "refresh"
        self._render_status()
        self.run_worker(self._refresh_async(), name="digest-refresh", group="digest-refresh")

    async def _refresh_async(self) -> None:
        try:
            try:
                snap = await asyncio.to_thread(DM.refresh_facts, self.cfg)
            except Exception as e:
                self._message = f"[red]refresh failed: {escape(str(e) or repr(e))}[/]"
                return
            self._signature = snap.signature        # taken after the write: the next poll is a no-op
            self._message = f"refreshed {dt.datetime.now().strftime('%H:%M:%S')}"
            self._paint(snap, keep=True)
        except NoMatches:
            return
        finally:
            self._busy = None
            try:
                self._render_status()
            except NoMatches:
                pass

    # --- R: the one explicit model call --------------------------------------------------

    def start_prose(self) -> None:
        if self._busy:
            return
        if self.snapshot is None:
            self._message = "no digest to summarise - press r first"
            self._render_status()
            return
        self._busy = "prose"
        self._render_status()
        self.run_worker(self._prose_async(self.snapshot), name="digest-prose",
                        group="digest-prose")

    async def _prose_async(self, snap) -> None:
        try:
            try:
                new = await asyncio.to_thread(DM.generate_prose, self.cfg, snap)
            except Exception as e:      # generate_prose catches its own; belt and braces
                self._message = f"[red]summarise failed: {escape(str(e) or repr(e))}[/]"
                return
            # Only the prose file changed unless something outside rewrote the facts meanwhile:
            # then leave the signature alone so the next poll loads them.
            if self._signature and new.signature[0] == self._signature[0]:
                self._signature = new.signature
            self.snapshot = new
            err = DM.prose_error(new.payload)
            self._message = (f"[red]summarise failed: {escape(err)}[/]" if err
                             else f"summarised {dt.datetime.now().strftime('%H:%M:%S')}")
            self._render_summary()
            self._render_notes()
        except NoMatches:
            return
        finally:
            self._busy = None
            try:
                self._render_status()
            except NoMatches:
                pass

    # --- enter ---------------------------------------------------------------------------

    def open_selected(self) -> None:
        row = self.current_row()
        if row and row.campaign:
            self.post_message(OpenCampaign(row.campaign, None, self))

    def select_campaign(self, cid: str) -> None:
        """Restore the cursor after the detail modal dismisses (SPEC-0407)."""
        row = self.current_row()
        if row is not None and row.campaign == cid:
            return
        for i, row in enumerate(self.rows):
            if row.campaign == cid:
                self.table.move_cursor(row=i)
                return
