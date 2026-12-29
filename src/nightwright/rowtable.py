"""A Rich table that draws many simple rows quickly (SPEC-0696)."""
from __future__ import annotations

from rich.cells import cell_len
from rich.segment import Segment
from rich.table import Table

_MIN_ROWS = 20                  # below this Rich itself is quick enough


class RowTable(Table):
    """A `Table` whose rows are written directly when every column fits unwrapped, each line of a
    cell padded to its column. Rich draws the frame, the header and the first row, and
    the direct form of the first row must equal it; in any other case Rich draws everything."""

    def __rich_console__(self, console, options):
        lines = self._direct(console, options) if len(self.rows) >= _MIN_ROWS else None
        if lines is None:
            yield from super().__rich_console__(console, options)
        else:
            yield from lines

    def _direct(self, console, options):
        if (self.title or self.caption or self.show_footer or self.show_lines or self.row_styles
                or self.expand or self.width is not None or self.style != "none"
                or any(row.style or row.end_section for row in self.rows)
                or any(not c.no_wrap or c.justify != "left" or c.width or c.max_width or c.ratio
                       for c in self.columns)):
            return None
        texts, widths = [], []
        for column in self.columns:
            cells = list(column.cells)
            if any(not isinstance(c, str) or c.endswith("\n") or "\t" in c for c in cells):
                return None
            drawn = [console.render_str(c, highlight=False).split("\n", allow_blank=True)
                     for c in cells]
            drawn = [[(line, line.cell_len) for line in lines] for lines in drawn]
            sizes = [size for lines in drawn for _, size in lines]
            header = console.render_str(column.header) if isinstance(column.header, str) \
                else column.header
            widths.append(max([*sizes, header.cell_len, column.min_width or 0]))
            texts.append(drawn)

        first = self._first_row_only(widths)
        framed = list(Segment.split_lines(Table.__rich_console__(first, console, options)))
        styles = [console.get_style(c.style or "none") for c in self.columns]

        def rows(n):
            for y in range(max(1, *(len(cells[n]) for cells in texts))):
                out = []
                for at, cells in enumerate(texts):
                    size = 0
                    if y < len(cells[n]):
                        text, size = cells[n][y]
                        segments = text.render(console)
                        out.extend(Segment.apply_style(segments, styles[at]) if styles[at]
                                   else segments)
                    last = at == len(texts) - 1
                    out.append(Segment(" " * (widths[at] - size + (0 if last else 3))))
                yield out

        def plain(line):
            return "".join(s.text for s in line)

        mine = [plain(line) for line in rows(0)]
        drawn = [plain(line) for line in framed]
        at = next((n for n, line in enumerate(drawn)
                   if line.strip() and line.strip() == mine[0].strip()), None)
        if at is None or mine[0][:1].isspace():
            return None
        left = drawn[at][:drawn[at].index(mine[0].strip())]
        right = drawn[at][len(left + mine[0]):]
        if cell_len(drawn[at]) > options.max_width \
                or drawn[at:at + len(mine)] != [left + line + right for line in mine]:
            return None                                 # Rich would shorten a column
        out = []

        def add(line):
            out.extend(line)
            out.append(Segment.line())

        for line in framed[:at]:
            add(line)
        for n in range(len(self.rows)):
            for line in rows(n):
                add([Segment(left), *line, Segment(right)])
        for line in framed[at + len(mine):]:
            add(line)
        return out

    def _first_row_only(self, widths) -> Table:
        first = Table(box=self.box, header_style=self.header_style, pad_edge=self.pad_edge,
                      padding=self.padding, show_header=self.show_header,
                      show_edge=self.show_edge, collapse_padding=self.collapse_padding,
                      border_style=self.border_style, safe_box=self.safe_box)
        for column, width in zip(self.columns, widths):
            first.add_column(column.header, style=column.style, header_style=column.header_style,
                             no_wrap=True, overflow=column.overflow, min_width=width)
        first.add_row(*(next(iter(column.cells)) for column in self.columns))
        return first
