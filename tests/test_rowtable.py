"""`rowtable.RowTable` draws what Rich draws (SPEC-0696)."""
import io

import pytest
from rich import box
from rich.console import Console
from rich.table import Table

from nightwright.rowtable import RowTable

pytestmark = pytest.mark.fast

ROWS = [(f"[bold]IDEA-{n}[/]", "TODO" if n % 3 else "[green]IDEA ⇢ PR[/]", "", f"[dim]{n}d[/]",
         f"[red]headline {'x' * (n % 40)} 日本語 \\[tag] é[/]") for n in range(60)]


def _draw(cls, width, rows=ROWS, color=None, **column):
    con = Console(file=io.StringIO(), width=width, force_terminal=color is not None,
                  color_system=color, legacy_windows=False)
    t = cls(box=box.SIMPLE_HEAVY, header_style="dim", pad_edge=False)
    for name in ("id", "state", "q", "age"):
        t.add_column(name, no_wrap=True, min_width=4, style="cyan" if name == "age" else None)
    t.add_column("idea", **{"no_wrap": True, "overflow": "ellipsis", **column})
    for row in rows:
        t.add_row(*row)
    con.print(t)
    return con, t


def _seen(con):
    """`(character, style)` of the output; a blank has no visible style here."""
    out = []
    buffer = Console(file=io.StringIO(), width=con.width)
    from rich.text import Text
    for line in con.file.getvalue().split("\n"):
        text = Text.from_ansi(line)
        for n, char in enumerate(text.plain):
            style = text.get_style_at_offset(buffer, n)
            out.append((char, None if char == " " else (style.color, style.bold, style.dim)))
        out.append("\n")
    return out


@pytest.mark.parametrize("width", [40, 70, 81, 82, 83, 84, 85, 100, 160])
@pytest.mark.parametrize("rows", [ROWS, ROWS[:3], [], [("", "", "", "", "")] * 30,
                                  [*ROWS, ("a\nb", "", "", "", "two lines"), ("a", "\nb\n\nc", "", "", "")],
                                  [("[bold]a\nb[/]", "x", "", "", "first\n[dim]second[/]"), *ROWS],
                                  [*ROWS, ("a\n", "", "", "", "ends in a newline")]])
def test_the_text_equals_richs_at_every_width(width, rows):
    assert _draw(RowTable, width, rows)[0].file.getvalue() \
        == _draw(Table, width, rows)[0].file.getvalue()


def test_the_visible_styles_equal_richs():
    rows = [*ROWS, ("[bold]a\nb[/]", "x", "", "[red]1\n2[/]", "one")]
    assert _seen(_draw(RowTable, 160, rows, "truecolor")[0]) \
        == _seen(_draw(Table, 160, rows, "truecolor")[0])


@pytest.mark.parametrize("width,column,direct", [
    (160, {}, True), (50, {}, False), (160, {"justify": "right"}, False),
    (160, {"no_wrap": False}, False)])
def test_only_a_simple_table_that_fits_is_drawn_directly(width, column, direct):
    con, table = _draw(RowTable, width, **column)
    assert (table._direct(con, con.options) is not None) is direct
