"""SPEC-0620: the dashboard's colour tokens, their recolouring, the legend and the contrast
script."""
import re
import subprocess
import sys
from importlib import resources
from pathlib import Path

import pytest

pytestmark = pytest.mark.fast

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "dashboard_contrast.py"

# token -> (light, dark)
TOKENS = {
    "--c-ok": ("#137a3e", "#3ccf79"), "--c-on-ok": ("#ffffff", "#16181d"),
    "--c-wait": ("#8a6100", "#f0b429"), "--c-repeat": ("#a94a00", "#ff9248"),
    "--c-fail": ("#b3261e", "#ff6b64"), "--c-on-fail": ("#ffffff", "#16181d"),
    "--c-cost": ("#6b3fb5", "#b99bff"), "--c-cost-near": ("#a3246f", "#ff7ac0"),
    "--c-queue": ("#6b7280", "#8a919c"),
    "--c-time-1": ("#e8f1fd", "#17222f"), "--c-time-2": ("#cfe1fa", "#1b2f4a"),
    "--c-time-3": ("#b0cdf6", "#1f3d64"), "--c-time-4": ("#8fb8f1", "#254b7d"),
}
NOTICES = [".banner", ".confirm", ".confirm .summary", ".esc .auto", ".msg.warn",
           ".live.is-reconnecting", ".live.is-stalled", ".tone-warn"]


def shipped(name):
    return (resources.files("nightwright.agentic.dashboard") / "static" / name).read_text("utf-8")


def stylesheet():
    return re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)


def rules():
    return [([s.strip() for s in sel.split(",")],
             {k.strip(): v.strip() for k, _, v in (d.partition(":") for d in body.split(";"))
              if k.strip()})
            for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", stylesheet())]


def declared(selector):
    """What the rules that name exactly `selector` declare, a later rule winning."""
    out = {}
    for selectors, decls in rules():
        if selector in selectors:
            out.update(decls)
    assert out, selector
    return out


def users_of(token):
    """The selectors whose declarations reference `var(token)`."""
    return {s for selectors, decls in rules()
            if any(f"var({token})" in v for v in decls.values()) for s in selectors}


def root_blocks():
    """(light, dark) of the one bare `:root` block's `light-dark()` tokens (SPEC-0646)."""
    blocks = re.findall(r":root\s*\{([^{}]*)\}", stylesheet())
    assert len(blocks) == 1
    pairs = re.findall(r"(--[\w-]+)\s*:\s*light-dark\(([^,()]+),\s*([^,()]+)\);", blocks[0])
    return [{name: value[i] for name, *value in pairs} for i in (0, 1)]


def test_tokens_have_the_stated_values_in_both_schemes():
    light, dark = root_blocks()
    for name, (l, d) in TOKENS.items():
        assert (light[name], dark[name]) == (l, d), name
    assert (light["--line"], dark["--line"]) == ("#d9dde3", "#2b303a")


def test_each_token_is_declared_once():
    names = re.findall(r"(--[\w-]+)\s*:", stylesheet())
    assert names and len(names) == len(set(names))
    assert "--line: light-dark(#d9dde3, #2b303a);" in shipped("app.css")


def test_removed_names_and_literals_are_absent():
    css = shipped("app.css")
    for gone in ("--green", "--amber", "--red", "#1a7f37", "#9a6700"):
        assert gone not in css, gone
    assert not re.search(r"(?<![-\w])color\s*:\s*#fff", css, re.I)


def contrast(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True)


def test_contrast_script_passes_the_shipped_stylesheet():
    r = contrast()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FAIL" not in r.stdout and "dark --c-on-ok on --c-ok" in r.stdout


@pytest.mark.parametrize("old,new,pair", [
    ("--c-wait: light-dark(#8a6100, #f0b429);", "--c-wait: light-dark(#f0b429, #f0b429);",
     "light --c-wait on --bg"),
    ("--c-on-ok: light-dark(#ffffff, #16181d);", "--c-on-ok: light-dark(#ffffff, #ffffff);",
     "dark --c-on-ok on --c-ok"),
    ("--c-time-4: light-dark(#8fb8f1, #254b7d);", "--c-time-4: #8fb8f1;",    # no dark value
     "dark --fg on --c-time-4: missing"),
    ("--muted: light-dark(#5d6572, #9aa2ae);", "--muted: light-dark(#9aa2ae, #9aa2ae);",   # SPEC-0657
     "light --muted on --c-fail/12"),
    ("--fg: light-dark(#16181d, #e8eaee);", "--fg: light-dark(#16181d, #333333);",
     "dark --fg on --c-ok/12"),
])
def test_contrast_script_names_a_failing_or_missing_token(tmp_path, old, new, pair):
    css = shipped("app.css")
    assert css.count(old) == 1
    path = tmp_path / "app.css"
    path.write_text(css.replace(old, new), "utf-8")
    r = contrast(path)
    assert r.returncode == 1
    assert f"FAIL {pair}" in r.stdout


def test_health_dot_colours_and_four_distinct_glyphs():
    glyphs = []
    for level, token, glyph in (("green", "--c-ok", "✓"), ("amber", "--c-wait", "!"),
                                ("red", "--c-fail", "■"), ("grey", "--grey", "?")):
        assert declared(f".dot.{level}")["background"] == f"var({token})"
        glyphs.append(declared(f".dot.{level}::after")["content"])
        assert glyphs[-1] == f'"{glyph}"'
    assert len(set(glyphs)) == 4
    assert declared(".dot::after")["color"] == "var(--card)"


def test_current_strokes():
    for sel in (".is-current .flow-box", ".is-current .flow-ring", ".is-current .flow-frame"):
        d = declared(sel)
        assert (d["stroke"], d["stroke-width"]) == ("var(--c-ok)", "2"), sel


@pytest.mark.parametrize("shape", ["box", "frame"])
def test_parked_and_waiting_strokes(shape):
    for owner in ("human", "conductor"):
        assert declared(f".owner-{owner} .flow-{shape}")["stroke"] == "var(--c-wait)"
    d = declared(f".is-waiting .flow-{shape}")
    assert (d["stroke"], d["stroke-dasharray"]) == ("var(--c-wait)", "1 3")


def test_buttons():
    for sel in ("button.opt", "button.primary"):
        assert declared(sel)["border-color"] == "var(--c-ok)", sel
    d = declared("button.primary")
    assert (d["background"], d["color"]) == ("var(--c-ok)", "var(--c-on-ok)")


def test_progress_accents():
    for sel, token in (("progress", "--c-ok"), ("progress.warn", "--fg"),
                       ("progress.crit", "--c-fail")):
        assert declared(sel)["accent-color"] == f"var({token})", sel


def test_live_indicator():
    assert declared(".live.is-live")["color"] == "var(--c-ok)"
    assert declared(".live.is-offline")["color"] == "var(--c-fail)"
    for sel in (".live.is-reconnecting", ".live.is-stalled"):
        assert declared(sel)["color"] == "var(--fg)", sel
        assert declared(f"{sel}::before")["content"] == '"⚠ "', sel


def test_banner_and_confirm():
    for sel in (".banner", ".confirm"):
        assert declared(sel)["border"] == "1px solid var(--fg)", sel
    for sel in (".banner::before", ".confirm .summary::before"):
        assert declared(sel)["content"] == '"⚠ "', sel


def test_notes_and_messages():
    for sel in (".esc .auto", ".msg.warn"):
        assert declared(sel)["color"] == "var(--fg)", sel
        assert declared(f"{sel}::before")["content"] == '"⚠ "', sel
    assert declared(".msg.err")["color"] == "var(--c-fail)"
    assert declared(".msg.ok")["color"] == "var(--c-ok)"


def test_story_tones():
    for tone, token in (("ok", "--c-ok"), ("bad", "--c-fail")):
        assert declared(f".tone-{tone}")["border-left-color"] == f"var({token}) !important"
        assert declared(f".tl-kid.tone-{tone}")["color"] == f"var({token})"
    d = declared(".tone-warn")
    assert d["border-left-color"] == "var(--fg) !important"
    # `button.tl-line` sets the border shorthand with a higher specificity
    assert d["border-left-style"] == "double !important"


TIMEOUT_BOX = (".flow-node.is-timeout:not(.is-current):not(.is-parked):not(.is-waiting)"
               ":not(.is-abandoned):not(:focus-visible) .flow-box")


def test_timeout_unreached_no_data_and_finding_marks():
    """SPEC-0625: the timeout outline leaves the four state classes and the focus outline alone."""
    for keep in ("is-current", "is-parked", "is-waiting", "is-abandoned", ":focus-visible"):
        assert f":not({'' if keep.startswith(':') else '.'}{keep})" in TIMEOUT_BOX
    d = declared(TIMEOUT_BOX)
    assert (d["stroke"], d["stroke-width"], d["stroke-dasharray"]) == ("var(--c-fail)", "2", "8 4")
    d = declared(".flow-node.is-unreached .flow-box")
    assert (d["fill"], d["stroke"], d["stroke-dasharray"]) == ("var(--bg)", "var(--grey)", "3 4")
    assert declared(".flow-node.is-nodata") == {"opacity": "0.55"}
    assert declared(".flow-rbadge")["font-weight"] == "700"
    sev = declared(".sev")
    assert sev["color"] == "var(--fg)" and sev["border"] == "1px solid" and sev["border-radius"]
    assert declared(".sev-high")["border-color"] == "var(--c-fail)"
    assert declared(".sev-low")["border-color"] == "var(--grey)"
    assert declared(".findings .is-resolved")["opacity"] == "0.65"


def test_the_run_page_bar_colour_leaves_failed_and_passed_bars_alone():
    """SPEC-0672: the page's blue must not outrank the red and green of an opened item's bars."""
    blue = [s for selectors, decls in rules() for s in selectors
            if s.startswith("body.is-run .it-fill") and "background" in decls]
    assert blue and all(":not(.is-ok)" in s and ":not(.is-fail)" in s for s in blue), blue


def test_wait_and_fail_are_used_only_where_stated():
    assert {s for s in users_of("--c-wait") if not s.startswith("body.home")} == {
        ".dot.amber", ".swatch-wait",
        ".owner-human .flow-box", ".owner-conductor .flow-box", ".is-waiting .flow-box",
        ".owner-human .flow-frame", ".owner-conductor .flow-frame", ".is-waiting .flow-frame",
        ".handover .park-move.is-you",                       # SPEC-0629: it waits for the human
        "#road-list button.is-parked",                       # SPEC-0638
        ".road-swatch.is-park",  # SPEC-0706: the key's parked swatch
        ".say-wait", ".tk-box.is-held", ".tk-step.is-parked", ".tk-step.is-waiting",  # SPEC-0640
        ".tk-step.is-parked i", ".tk-step.is-waiting i",
        ".run-mark.is-minor .run-sev",                       # SPEC-0648: a finding's mark
        ".pane-sev.is-minor",                                # SPEC-0650: the same mark, in the pane
        ".item-body .it-step.is-there", ".item-body .it-ac.is-partly",        # SPEC-0657
        ".it-steps li.is-warn .it-icon",
        "body.is-run .item-body .it-step.is-there",           # SPEC-0672: the campaign page's look
        "body.is-run .item-body .it-step.is-there::before",
        "body.is-run .tc-mark:hover .tc-diamond",             # SPEC-0672: the mockup's hovered decision
        "#ideas .p-stop", "#ideas .p-wait", "#ideas .q",      # SPEC-0780: the mockup's waiting marks
        "#ideas .qs li::before",                             # SPEC-0790: an open question's "?"
        "#story .st-q", "#story .st-ask"}                    # SPEC-0973: what waits for the person
    assert {s for s in users_of("--c-fail") if not s.startswith("body.home")} == {".pane-sev.is-hi", ".tc-bar.is-bad .tc-fill",     # SPEC-0650
                                    ".dot.red", "progress.crit", ".live.is-offline", ".msg.err",
                                    ".tone-bad", ".tl-kid.tone-bad",
                                    ".is-repeat-high .flow-stack", ".flow-edge.is-repeat-high",
                                    ".flow-arrow.is-repeat-high", ".flow-pill.is-repeat-high",
                                    ".swatch-repeat-high", ".sev-high", ".swatch-timeout",
                                    ".run-back", ".run-arrow", ".run-node.is-bad .run-box",   # SPEC-0648
                                    ".run-graph .run-score.is-fail", ".run-mark.is-hi .run-sev",
                                    ".run-regate",            # SPEC-0649: closing to gate triage
                                    ".it-removed", ".it-diff tr.is-del", ".item-body .it-ac.is-not",   # SPEC-0657
                                    ".it-tile.is-fail b", ".it-fail",
                                    ".it-call", ".it-fill.is-fail", ".it-steps li.is-bad .it-icon",
                                    "body.is-run .it-col-fill.is-fail",      # SPEC-0672: a failed round's column
                                    "#ideas .find-row .sev.major", "#ideas .find-row .sev.must_fix",  # SPEC-0790
                                    "#system .lane-main .v",     # SPEC-0903: the mockup's main-failing lane
                                    TIMEOUT_BOX}
    assert not (users_of("--c-wait") | users_of("--c-fail")) & set(NOTICES)


def test_legend_is_outside_the_views_with_its_entries():
    html = shipped("index.html")
    assert html.count('<details id="legend" class="card">') == 1
    start = html.index('<details id="legend"')
    legend = html[start:html.index("</details>", start)]
    assert "<summary>Legend</summary>" in legend
    entries = re.findall(r'<p class="legend-item"><span class="swatch (swatch-[\w-]+)"[^>]*></span>'
                         r'<span[^>]*>([^<]+)</span><span>([^<]+)</span></p>', legend)
    assert entries == [("swatch-ok", "✓", "OK, current or ready"),
                       ("swatch-wait", "…", "waiting"),
                       ("swatch-queue", "▨", "queue wait"),
                       ("swatch-idle", "‖", "other wait"),
                       ("swatch-work", "◧", "share of work time"),
                       ("swatch-slow", "⏱", "slower than the project median"),
                       ("swatch-repeat", "⧉", "repeated (2 visits)"),
                       ("swatch-repeat-high", "⧉", "3 or more visits, or at the loop limit"),
                       ("swatch-loop", "↻", "loop-back taken"),
                       ("swatch-cost", "▬", "cost: highest run's share of its cap"),
                       ("swatch-cost-near", "▲", "80% of cap or more"),
                       ("swatch-loopcost", "▨", "cost of fix loops"),
                       ("swatch-typical", "│", "typical campaign cost"),
                       ("swatch-timeout", "◷", "timed out"),
                       ("swatch-unreached", "◌", "never reached"),
                       ("swatch-nodata", "○", "no data"),
                       ("swatch-rbadge", "R×N", "same finding in N loops")]
    assert "repeating-linear-gradient" in declared(".swatch-queue")["background"]
    assert "var(--c-queue)" in declared(".swatch-queue")["background"]
    assert declared(".swatch-idle")["background"] == "var(--c-queue)"
    assert declared(".swatch-work")["background"] == "var(--c-time-4)"
    assert declared(".swatch-slow")["border"] == "1px solid var(--fg)"
    assert declared(".swatch-ok")["border"] == "3px solid var(--c-ok)"
    assert declared(".swatch-wait")["border"] == "3px dotted var(--c-wait)"
    # outside the four view containers, so routing never hides it
    after_views = html.index("</section>", html.index('<div id="agg-other">'))
    after_views = html.index("</section>", after_views + 1)
    assert start > after_views
    before = html[:start]
    for tag in ("main", "section", "details", "div"):
        assert len(re.findall(rf"<{tag}\b", before)) == before.count(f"</{tag}>"), tag
    assert "<style" not in html and not re.search(r"\sstyle\s*=", html)


def test_time_swatch_backgrounds():
    """SPEC-0648 removed the time bar; its legend swatches stay."""
    assert declared(".swatch-idle")["background"] == "var(--c-queue)"
    assert declared(".swatch-work")["background"] == "var(--c-time-4)"
    background = declared(".swatch-queue")["background"]
    assert background.startswith("repeating-linear-gradient(") and "var(--c-queue)" in background


def test_repetition_marks():
    """SPEC-0623: the stacks, the long-dashed loop-backs and their swatches."""
    d = declared(".flow-stack")
    assert (d["fill"], d["stroke-width"]) == ("none", "1.5")
    for level, token, pill in (("is-repeat", "--c-repeat", "1"), ("is-repeat-high", "--c-fail", "2")):
        assert declared(f".{level} .flow-stack")["stroke"] == f"var({token})"
        d = declared(f".flow-edge.{level}")
        assert (d["stroke"], d["stroke-width"], d["stroke-dasharray"]) == (f"var({token})", "2", "7 3")
        assert declared(f".flow-arrow.{level}")["fill"] == f"var({token})"
        d = declared(f".flow-pill.{level}")
        assert (d["stroke"], d["stroke-width"]) == (f"var({token})", pill)
    d = declared(".flow-edge.is-untaken")                 # a skipped edge keeps its short grey dash
    assert (d["stroke"], d["stroke-width"], d["stroke-dasharray"]) == ("var(--grey)", "1", "3 3")
    for sel, token, outlines in ((".swatch-repeat", "--c-repeat", 1),
                                 (".swatch-repeat-high", "--c-fail", 2)):
        d = declared(sel)
        assert d["border"] == f"2px solid var({token})"
        assert d["box-shadow"].count(f"var({token})") == outlines
    assert declared(".swatch-loop")["border-top"] == "2px dashed var(--c-repeat)"


def test_cost_marks():
    """SPEC-0624: the node gauge, the header's bar and their swatches."""
    d = declared(".flow-gauge-track")
    assert (d["fill"], d["stroke"], d["stroke-width"]) == ("var(--card)", "var(--muted)", "1")
    assert declared(".flow-gauge")["fill"] == "var(--c-cost)"
    assert declared(".is-near-cap .flow-gauge")["fill"] == "var(--c-cost-near)"
    assert declared(".flow-tag")["font-weight"] == "700"
    bar = declared(".cost-bar")
    assert (bar["position"], bar["display"]) == ("relative", "flex") and "var(--muted)" in bar["border"]
    assert declared(".cost-first")["background"] == "var(--c-cost)"
    assert declared(".cost-bar.is-near .cost-first")["background"] == "var(--c-cost-near)"
    for sel, token in ((".cost-loop", "--c-cost"), (".cost-bar.is-near .cost-loop", "--c-cost-near"),
                       (".swatch-loopcost", "--c-cost")):
        background = declared(sel)["background"]
        assert background.startswith("repeating-linear-gradient(135deg,"), sel
        assert f"var({token})" in background, sel
    tick = declared(".cost-tick")
    assert (tick["position"], tick["width"], tick["background"]) == ("absolute", "2px", "var(--fg)")
    assert tick["top"].startswith("-") and tick["bottom"].startswith("-")        # taller than the bar
    assert declared(".swatch-cost")["background"] == "var(--c-cost)"
    assert declared(".swatch-cost-near")["background"] == "var(--c-cost-near)"
    assert declared(".swatch-typical")["border-left"] == "2px solid var(--fg)"
    assert users_of("--c-cost-near") == {
        ".is-near-cap .flow-gauge", ".cost-bar.is-near .cost-first",
        ".cost-bar.is-near .cost-loop", ".swatch-cost-near"}
    cost = [decls for selectors, decls in rules()
            if any(re.search(r"cost|flow-gauge|swatch-typical", s) for s in selectors)]
    assert cost and not any("--c-fail" in v or "--c-ok" in v for d in cost for v in d.values())


# ---- SPEC-0657: the opened item ----

def test_the_diff_text_is_checked_on_both_tints_in_both_schemes():
    out = contrast().stdout
    for scheme in ("light", "dark"):
        for fg in ("--fg", "--muted"):
            for tint in ("--c-ok/12", "--c-fail/12"):
                assert f"ok   {scheme} {fg} on {tint}:" in out
    for row, token in (("is-add", "--c-ok"), ("is-del", "--c-fail")):
        assert declared(f".it-diff tr.{row}")["background"] == f"color-mix(in srgb, var({token}) 12%, var(--card))"
    cell = declared(".it-diff td")
    assert (cell["white-space"], cell["overflow-wrap"]) == ("pre-wrap", "anywhere")


def test_the_suggested_fix_is_cut_to_three_lines_until_opened():
    cut = declared(".item-body .it-fix:not(.is-open) .it-clamp")
    assert (cut["display"], cut["-webkit-line-clamp"], cut["overflow"]) == ("-webkit-box", "3", "hidden")
    assert cut["-webkit-box-orient"] == "vertical"
    assert declared(".item-body .it-fix:not(.is-open) .it-clamp ~ .it-clamp") == {"display": "none"}


def test_full_texts_show_on_focus_and_hover_does_not_move_them():
    for kind in (".it-tag", ".it-ac"):
        assert declared(f"{kind}:focus-visible .it-long") == {"display": "inline"}
        assert declared(f"{kind}:focus-visible .it-short") == {"display": "none"}
    # hover is the title attribute: a tile that grows under the pointer wraps away from it and back
    assert not re.search(r"\.it-(tag|ac):hover", stylesheet())


def test_an_opened_items_rows_share_one_value_column():
    row = declared("body.is-run #drill-pane .item-body .row")
    assert (row["display"], row["grid-template-columns"]) == ("grid", "8.5rem minmax(0, 1fr)")


def test_an_opened_item_has_touch_targets_and_no_sideways_scroll():
    narrow = "".join(re.findall(r"@media \(max-width: 820px\) \{(.*?)\n\}", stylesheet(), re.S))
    assert (".item-body button, .item-body summary, .item-head button, .item-body .it-tag, .item-body .it-ac "
            "{ min-height: 44px; }") in narrow
    assert ".it-nav button { min-width: 44px; }" in narrow
    body = declared(".item-body")
    assert (body["overflow-x"], body["overflow-wrap"], body["min-width"]) == ("hidden", "anywhere", "0")
    assert declared(".it-error")["overflow-wrap"] == "anywhere"
