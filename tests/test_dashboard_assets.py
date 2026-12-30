"""SPEC-0413: the asset allowlist and the static checks over the shipped page files."""
import re
import subprocess
from importlib import resources
from pathlib import Path

import pytest

from nightwright.agentic import flow
from nightwright.rules import INTERNAL_PROJECT
from nightwright.agentic.dashboard import assets

pytestmark = pytest.mark.fast

EXPECTED_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "img-src 'self' data:; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
                "form-action 'none'; frame-ancestors 'none'")
FILES = {"index.html": "text/html; charset=utf-8", "app.js": "application/javascript; charset=utf-8",
         "app.css": "text/css; charset=utf-8", "flow.js": "application/javascript; charset=utf-8",
         "lanes.js": "application/javascript; charset=utf-8",
         "runpage.js": "application/javascript; charset=utf-8",
         "runpanels.js": "application/javascript; charset=utf-8",
         "runitems.js": "application/javascript; charset=utf-8",
         "picview.js": "application/javascript; charset=utf-8",
         "theme.js": "application/javascript; charset=utf-8",
         "worknames.js": "application/javascript; charset=utf-8",
         "ideas.js": "application/javascript; charset=utf-8",
         "system.js": "application/javascript; charset=utf-8",
         "story.js": "application/javascript; charset=utf-8",
         "ideas_reader.js": "application/javascript; charset=utf-8",
         "pictures.js": "application/javascript; charset=utf-8",
         "map_view.js": "application/javascript; charset=utf-8",
         "push.js": "application/javascript; charset=utf-8",
         "sw.js": "application/javascript; charset=utf-8",
         "manifest.webmanifest": "application/manifest+json"}
SVG_NS = "http://www.w3.org/2000/svg"                        # SPEC-0610: createElementNS only


def shipped(name):
    return (resources.files("nightwright.agentic.dashboard") / "static" / name).read_text("utf-8")


def test_read_asset_allow_table():
    for path, name in (("/", "index.html"), ("/app.js", "app.js"), ("/app.css", "app.css"),
                       ("/flow.js", "flow.js"), ("/lanes.js", "lanes.js"), ("/runpage.js", "runpage.js"), ("/runpanels.js", "runpanels.js"),
                       ("/runitems.js", "runitems.js"), ("/ideas.js", "ideas.js"),
                       ("/picview.js", "picview.js"),
                       ("/system.js", "system.js"), ("/story.js", "story.js"),
                       ("/ideas_reader.js", "ideas_reader.js"),
                       ("/pictures.js", "pictures.js"), ("/map_view.js", "map_view.js"),
                       ("/theme.js", "theme.js"), ("/worknames.js", "worknames.js"),
                       ("/push.js", "push.js"), ("/sw.js", "sw.js"),
                       ("/manifest.webmanifest", "manifest.webmanifest")):
        data, ctype = assets.read_asset(path)
        assert data == shipped(name).encode("utf-8") and data
        assert ctype == FILES[name]
    assert set(assets.ROUTES) == {"/", "/app.js", "/home.js", "/app.css", "/flow.js", "/lanes.js", "/runpage.js", "/runpanels.js", "/runitems.js", "/picview.js",
                                  "/theme.js", "/worknames.js", "/ideas.js", "/system.js", "/story.js", "/ideas_reader.js", "/pictures.js", "/map_view.js",
                                  "/push.js", "/sw.js", "/manifest.webmanifest",
                                  "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"}
    for icon in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
        data, ctype = assets.read_asset("/" + icon)
        assert data.startswith(b"\x89PNG") and ctype == "image/png"


@pytest.mark.parametrize("path", ["/index.html", "/../x", "/app.js?x=1", "/static/app.js", "",
                                  "app.js", "/app.js/", "//app.js", "/App.js", "/app.css#x"])
def test_read_asset_denies_everything_else(path):
    assert assets.read_asset(path) is None


def test_csp_is_one_line_and_exact():
    assert assets.CSP == EXPECTED_CSP and "\n" not in assets.CSP


FORBIDDEN_JS = ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                "new Function", "EventSource", "setInterval", "XMLHttpRequest",
                'setAttribute("style"', "setAttribute('style'"]


@pytest.mark.parametrize("name", ["app.js", "flow.js", "lanes.js", "runpage.js", "runpanels.js", "runitems.js", "picview.js", "theme.js", "worknames.js", "ideas.js", "ideas_reader.js", "pictures.js", "map_view.js", "system.js", "story.js"])
def test_app_js_forbidden_tokens(name):
    js = shipped(name)
    assert [t for t in FORBIDDEN_JS if t in js] == []
    assert not re.search(r"""setAttribute\(\s*["'](href|src|action)["']""", js)


def test_no_external_urls_in_any_file():
    for name in FILES:
        text = shipped(name)
        if name in ("flow.js", "app.js", "runpage.js", "runpanels.js", "pictures.js", "system.js", "story.js"):    # the SVG namespace, no request
            text = text.replace(f'"{SVG_NS}"', '""')
        assert "http://" not in text and "https://" not in text, name
        assert not re.search(r"""(?:["'(=]\s*)//[A-Za-z0-9]""", text), name       # protocol-relative
        assert "@import" not in text, name


def test_flow_js_names_no_node_and_sets_no_style():
    js = shipped("flow.js")
    assert js.count(SVG_NS) == 1
    for node in flow.definition()["nodes"]:
        assert not re.search(rf"""["'`]{node["id"]}["'`]""", js), node["id"]
    assert not re.search(r"""\bstyle\s*[=:(]|["'`]style["'`]|\.style\b""", js)


def test_flow_label_size_is_pinned():
    """SPEC-0610: labels are at least 10 px only at 10 viewBox units or more in a graph as wide
    as its card, and the overlap check in page_logic.test.js (6 units a character) holds only
    up to 10. A change here has to move that check and the renderer's layout with it."""
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    rules = [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]

    def values(cls, prop):
        return [v.strip() for sel, body in rules if re.search(rf"\.{cls}(?![-\w])", sel)
                for v in re.findall(rf"(?<![-\w]){prop}\s*:\s*([^;]+)", body)]

    assert values("flow-label", "font-size") == ["10px"]
    assert values("flow-label", "font") == []                 # no shorthand overrides it
    assert values("flow-graph", "width") == ["100%"]


def test_drilldown_flow_card_and_text_size():
    """SPEC-0611: the flow card sits before the parked card and the pane; its figures are 10
    units."""
    html = shipped("index.html")
    assert html.index('id="drill-draw"') < html.index('id="drill-state"') \
        < html.index('id="drill-pane"') < html.index('id="drill-tip"')   # SPEC-0650, SPEC-0658
    css = shipped("app.css")
    assert re.search(r"\.flow-fig, \.flow-count, \.flow-frame-label \{[^}]*font-size: 10px", css)
    assert re.search(r"\.card\.flow-full \{ padding-left: 0\.5rem; padding-right: 0\.5rem; \}", css)


def css_rules():
    """`(selectors, declarations)` per rule of app.css, comments dropped."""
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    return [([s.strip() for s in sel.split(",")],
             {k.strip(): v.strip() for k, _, v in (d.partition(":") for d in body.split(";"))
              if k.strip()})
            for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def declared(selector):
    """What the rules that name exactly `selector` declare, a later rule winning."""
    out = {}
    for selectors, decls in css_rules():
        if selector in selectors:
            out.update(decls)
    return out


def road_rules():
    return [(sel, decls) for sel, decls in css_rules() if any("road" in s for s in sel)]


def test_roadmap_wraps_and_never_scrolls_sideways():
    """SPEC-0638: long ids, titles and reasons wrap, and only a long chain's own box scrolls
    sideways."""
    assert '<div id="road-list"></div>' in shipped("index.html")
    assert declared("#road-list")["overflow-wrap"] == "anywhere"
    assert declared(".road-scroll")["overflow-x"] == "auto"
    assert declared(".road-scroll")["max-width"] == "100%"
    wide = shipped("app.css").split("@media (max-width: 760px) {")[0]
    assert re.search(r"\.road-graph \{[^}]*grid-auto-flow: column; grid-auto-columns: minmax\(10rem, 1fr\)", wide)
    assert declared(".road-panel button.camp")["background"] == "var(--card)"
    for button in ("road-close", "camp"):                   # they sit on the panel's --fg
        rule = f"#road-list .road-panel button.{button}:focus-visible"
        assert declared(rule)["outline-color"] == "var(--card)", button
    assert re.search(r"\.road-solo \{[^}]*grid-template-columns: repeat\(auto-fill, minmax\(min\(235px, 100%\), 1fr\)\)", wide)
    for selectors, decls in road_rules():
        if selectors == [".road-no"]:           # SPEC-0690: each half of `idea / spec` is unbroken
            assert decls == {"white-space": "nowrap"}
        elif selectors == ["#road .pj"]:        # SPEC-0690: undoes `.pj`'s nowrap, so a long name wraps
            assert decls["white-space"] == "normal"
        elif selectors != [".road-scroll"]:
            assert not {"overflow-x", "white-space", "text-overflow"} & set(decls), selectors


def test_roadmap_targets_are_tall_focusable_and_use_tokens():
    """SPEC-0638: every button of the view is a 44 px target with a focus outline; colors come
    from the SPEC-0620 variables, tints by `color-mix` with the card."""
    assert declared("#road-list button")["min-height"] == "44px"
    assert declared("#road-list button:focus-visible")["outline"].endswith("var(--fg)")
    for selectors, decls in road_rules():
        if "min-height" in decls and any("button" in s for s in selectors):
            assert int(decls["min-height"].removesuffix("px")) >= 44, selectors
    for scroller in ("#road", ".top"):
        assert declared(scroller)["overflow-anchor"] == "none", scroller
    assert 'id="topbar" class="top"' in shipped("index.html")
    token = r"var\(--[a-z][a-z0-9-]*\)"
    colour = (rf"{token}|none|inherit|color-mix\(in srgb, {token} \d+%, {token}\)|"
              rf"repeating-linear-gradient\(135deg, {token} 0 3px, transparent 3px 6px\)")
    for selectors, decls in road_rules():
        for prop in {"color", "background", "fill", "stroke"} & set(decls):
            assert re.fullmatch(colour, decls[prop]), (selectors, prop)


def test_roadmap_phone_folds_lanes_and_hides_the_lines():
    """SPEC-0638: at most 760 px the fold button shows, a folded lane hides its blocks, there are
    no lines or gaps, and blocks say all they wait for."""
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    wide, phone = css.split("@media (max-width: 760px) {")[0], css.split("@media (max-width: 760px) {")[1]
    phone = phone[:phone.index("\n}\n")]
    assert "#road-list button.road-fold { display: none; }" in wide
    assert ".road-wait.is-narrow { display: none; }" in wide
    assert "#road-list button.road-fold { display: inline-block;" in phone
    assert ".road-lane:not(.is-open) .road-body" in phone
    assert ".road-col:empty, .road-gap, .road-lines { display: none; }" in phone
    assert ".road-wait.is-wide { display: none; }" in phone
    assert ".road-wait.is-narrow { display: block; }" in phone


def test_roadmap_long_chains_wrap_into_bands_of_five():
    """SPEC-0691: a wrapped graph is five columns wide, with room for the lines between the bands
    and beside them; on a phone it is one column like any other."""
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    wide, phone = css.split("@media (max-width: 760px) {")[:2]
    rule = re.search(r"\.road-graph\.is-wrapped \{([^}]*)\}", wide).group(1)
    assert "grid-auto-flow: row; grid-template-columns: repeat(5, minmax(10rem, 1fr)); row-gap: 48px;" in rule
    assert "padding: 0 28px;" in rule
    assert "var WRAP = 5," in shipped("lanes.js")
    one = re.search(r"\.road-graph, \.road-graph\.is-wrapped \{([^}]*)\}", phone).group(1)
    assert "grid-template-columns: minmax(0, 1fr)" in one and "padding: 0;" in one


def test_roadmap_phone_fold_button_is_on_the_name_row():
    """SPEC-0639: at most 760 px the lane head is a grid, the title and the fold button share its
    first row and every other line spans both columns."""
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    wide, phone = css.split("@media (max-width: 760px) {")[0], css.split("@media (max-width: 760px) {")[1]
    phone = phone[:phone.index("\n}\n")]
    assert re.search(r"\.road-head \{ display: grid; grid-template-columns: minmax\(0, 1fr\) auto;", phone)
    assert ".road-head > * { grid-column: 1 / -1; }" in phone
    assert ".road-head > h3 { grid-column: 1; }" in phone
    assert ".road-head > .road-fold { grid-column: 2; }" in phone
    assert ".road-words:empty { display: none; }" in phone
    assert "#road-list button.road-fold { display: none; }" in wide
    assert not re.search(r"^\.road-head \{", wide, re.M)        # the wide head is not a grid


def test_roadmap_panel_action_area_has_no_box():
    """SPEC-0639: the resting action area draws nothing; the preview and messages keep a light
    surface, and what sits on the dark panel has a `--card` focus outline."""
    area = declared(".road-panel .road-act:not(:empty)")
    assert area == {"margin-top": "0.5rem"}
    for surface in (".road-panel .road-preview", ".road-panel .road-act .msg"):
        assert declared(surface)["background"] == "var(--card)", surface
        assert {"padding", "border-radius"} <= set(declared(surface)), surface
    assert declared(".road-panel .road-preview")["color"] == "var(--fg)"
    assert "color" not in declared(".road-panel .road-act .msg")    # ok / err / warn keep theirs
    assert declared("button")["background"] == "var(--card)"        # the go button's own look
    assert declared("button")["color"] == "var(--fg)"
    for rule in ("#road-list .road-panel button.road-go:focus-visible",
                 ".road-panel .road-preview:focus-visible",
                 ".road-panel .road-act .msg:focus-visible"):
        assert declared(rule)["outline-color"] == "var(--card)", rule


def test_the_roadmap_scripts_build_no_html_and_set_no_style():
    """SPEC-0638: text enters through `textContent`, styling is by class; the list is gone."""
    app = shipped("app.js")                       # other views set CSSOM styles
    road = app[app.index("---- the queue roadmap"):app.index("---- the campaign drilldown")]
    for name, text in (("app.js", road), ("lanes.js", shipped("lanes.js"))):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|\.style\b|[\"']style[\"']", text), name
    for name in ("app.js", "app.css"):
        assert not re.search(r"road-(row|details|section)\b", shipped(name)), name


def test_roadmap_actions_are_tall_focusable_and_wrap():
    """SPEC-0637: the action buttons are 44 px targets with a focus outline and wrap at 360 px."""
    button = declared(".road-act button")
    assert button["min-height"] == "44px" and button["max-width"] == "100%"
    assert button["overflow-wrap"] == "anywhere"
    assert declared(".road-act button:focus-visible")["outline"].endswith("var(--fg)")
    assert declared(".road-choices")["flex-wrap"] == "wrap"
    assert declared(".road-act")["min-width"] == "0"


def test_the_roadmap_diagram_is_gone():
    """SPEC-0635: no rule, renderer or container of the old diagram is left."""
    gone = r"road-(node|box|edge|arrow|status|cycle|cycles|external|member|project|legend|caption)\b"
    for name in ("app.css", "app.js", "flow.js", "index.html"):
        assert not re.search(gone, shipped(name)), name
    assert "renderRoadmap(doc, graph" not in shipped("flow.js")


def test_home_is_header_strip_alarm_grid_and_dock():
    """SPEC-0661: the old sections are gone; home.js draws into the three hosts, and the preview
    and its veil sit outside `main`. SPEC-0975: story.js's away line stands above the strip."""
    html = shipped("index.html")
    main = html[html.index('<main id="main">'):html.index("</main>")]
    assert re.findall(r'\bid="([^"]+)"', main) == ["main", "h-away", "h-strip", "h-alarm", "h-body"]
    assert '<div id="h-pv" role="dialog"' in html.split("</main>")[1]
    assert html.index('src="/home.js" defer') < html.index('src="/app.js" defer')


def test_home_strip_builds_the_usage_fact_from_the_usage_section():
    """SPEC-0893: no fact without a level; the fact opens the panel with the full lines."""
    js = shipped("home.js")
    strip = js[js.index("function strip()"):js.index("function alarm()")]
    assert 'else if (list(snap.usage).length) fact("usage:", "", usageWords(list(snap.usage)));' \
        in strip
    assert 'if (isErr(snap.usage)) fact("usage:", "", "usage unavailable");' in strip
    words = js[js.index("function usageWords("):js.index("function needsOf(")]
    assert "e.short" in words and "e.as_of" in words
    assert "e.label" in words                            # SPEC-0899
    panel = js[js.index("    usage: function () {"):js.index("    waits: function () {")]
    assert all(field in panel for field in ("e.text", "e.pace", "e.advice"))
    assert 'kind === "usage" && (isErr(snap.usage) || !list(snap.usage).length)' in js


def test_phone_home_targets_are_44_px():
    assert declared("body.home.phone button")["min-height"] == "44px"
    assert declared("body.home.phone button")["min-width"] == "44px"
    assert declared("body.home.phone select")["min-height"] == "44px"


def test_home_footer_is_quiet():
    """SPEC-0621: no card look on the footer."""
    foot = declared("#foot")
    assert foot["color"] == "var(--muted)" and foot["font-size"] == "0.85rem"
    assert foot["border-top"] == "1px solid var(--line)"
    assert "background" not in foot and "border" not in foot


def test_in_flight_rows_wrap_on_a_narrow_card():
    """SPEC-0640: facts beside the track; on a narrow card one column, wrapping chips, full-width
    Spec, current box and Close group, and no connectors."""
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    assert re.search(r"#flow \{ container-type: inline-size; \}", css)
    assert re.search(r"\.flight-row \{[^}]*grid-template-columns: minmax\(0,1fr\) 170px", css)
    assert re.search(r"\.track \{[^}]*flex-wrap: wrap", css)
    narrow = css[css.index("@container (max-width: 760px)"):css.index(".row-head {")]
    for rule in (r"\.flight-row \{ grid-template-columns: minmax\(0,1fr\);",
                 r"\.flight-facts \{ flex-direction: row; flex-wrap: wrap;",
                 r"\.track > li::before \{ display: none; \}",
                 r"\.track > li\.tk-spec, \.track > li\.tk-box, \.track > li\.tk-end \{ flex: 1 0 100%; \}",
                 r"\.tk-chip \{ flex: 0 1 auto;"):
        assert re.search(rule, narrow), rule
    for gone in (".flow-card", ".flight-row .flow-graph"):
        assert gone not in css, gone


def test_in_flight_colours_keep_one_meaning():
    """SPEC-0640: orange for repetition, amber for waiting or parked, green for the current step."""
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    rows = css[css.index("#flow { container-type"):css.index(".row-head {")]
    used = {}
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", rows):
        for token in re.findall(r"var\((--c-[a-z-]+)\)", body):
            used.setdefault(token, set()).update(s.strip() for s in selector.split(","))
    assert used == {
        "--c-repeat": {".say-back", ".tk-chip", ".tk-c b", ".tk-gauge", ".tk-gauge rect",
                       ".tk-gauge.is-none"},
        "--c-wait": {".say-wait", ".tk-box.is-held", ".tk-step.is-parked", ".tk-step.is-waiting",
                     ".tk-step.is-parked i", ".tk-step.is-waiting i"},
        "--c-ok": {".tk-step.is-current i"}}


def test_index_html_has_no_inline_code():
    html = shipped("index.html")
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S):
        assert "src=" in m.group(1) and m.group(2).strip() == ""
    assert "<style" not in html
    assert not re.search(r"\sstyle\s*=", html)
    assert not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    assert 'href="/app.css"' in html
    assert html.index('src="/flow.js" defer') < html.index('src="/lanes.js" defer') < html.index(
        'src="/app.js" defer')
    # SPEC-0646: the theme is set before the stylesheet applies, so the script blocks
    assert html.index('<meta name="color-scheme"') < html.index('src="/theme.js"') \
        < html.index('href="/app.css"') < html.index("</head>")
    assert re.findall(r'<script\b[^>]*src="/theme\.js"[^>]*>', html) == ['<script src="/theme.js">']


def test_css_layout_rules():
    css = shipped("app.css")
    for m in re.finditer(r"(?<![-\w])(min-width|width)\s*:\s*(\d+(?:\.\d+)?)px", css):
        assert float(m.group(2)) <= 360, m.group(0)
    assert re.search(r"overflow-wrap\s*:\s*anywhere", css)
    assert re.search(r"min-height\s*:\s*44px", css)
    assert "prefers-color-scheme" not in css                    # SPEC-0646: light-dark() tokens
    assert declared(":root")["color-scheme"] == "light dark"
    for theme in ("light", "dark"):
        assert declared(f':root[data-theme="{theme}"]') == {"color-scheme": theme}
    assert "url(" not in css


def ideas_css():
    """The rules SPEC-0780 added: everything from its comment to the end of app.css."""
    css = shipped("app.css")
    return css[css.index("/* SPEC-0780:"):]


def test_the_ideas_styles_reach_no_other_view():
    css = re.sub(r"/\*.*?\*/", "", ideas_css(), flags=re.S)
    selectors = [s.strip() for sel in re.findall(r"([^{}]+)\{[^{}]*\}", css) for s in sel.split(",")]
    own = ("#ideas ", "#ideas.", "#ideas{", "body.ideas", "html:has(body.ideas)", "#ideas-link")
    assert selectors and [s for s in selectors if s != "#ideas" and not s.startswith(own)] == []


def test_the_ideas_page_follows_the_theme_and_is_one_column_on_a_phone():
    css = ideas_css()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b(?![\w-])|\brgb\(|\bhsl\(", css)   # tokens only
    phone = css[css.index("@media (max-width: 47.5em)"):]
    for rule in ("#ideas .desk { grid-template-columns: minmax(0, 1fr); }",
                 "body.ideas:not(.reading) #ideas .reader { display: none; }",
                 "body.ideas.reading #ideas .list, body.ideas.reading #ideas .prow { display: none; }"):
        assert rule in phone
    assert declared("body.ideas #legend") == {"display": "none"}
    assert "#ideas .prow { flex: none; display: flex; flex-wrap: wrap; align-items: center; }" in css   # no shrink
    assert ("#ideas .projects { flex: 1 1 14rem; min-width: 0; display: flex; gap: 6px; padding: 10px .75rem; "
            "overflow-x: auto; }") in css


def test_the_ideas_reader_styles_are_with_the_ideas_styles():
    """SPEC-0790: under the scope check above, with media queries in em."""
    css = ideas_css()
    reader = css[css.index("/* SPEC-0790:"):]
    assert "#ideas .bar { position: sticky; top: 0;" in css      # the back bar stays while scrolling
    for rule in ("#ideas .path ", "#ideas .side ", "#ideas .pop ", "#ideas .clip ", "#ideas .prose "):
        assert rule in reader
    assert "#ideas .text, #ideas .talk, #ideas .side { grid-column: 1; grid-row: auto; }" in reader
    assert all(q.endswith("em") for q in re.findall(r"@media \((?:min|max)-width: ([^)]+)\)", reader))
    assert not re.search(r"""\bstyle\s*=|["'`]style["'`]""", shipped("ideas_reader.js"))


def test_the_ideas_reader_knows_which_project_owns_a_bare_spec_id():
    """SPEC-0790: a wait on another project's SPEC-NNNN is not looked up in this repo's specs."""
    assert f'var OWN_PROJECT = "{INTERNAL_PROJECT}";' in shipped("ideas_reader.js")


def test_no_ideas_data_or_built_mockup_is_committed():
    """SPEC-0780: the dump holds real idea text. A tree without git holds only what is committed."""
    root = Path(__file__).resolve().parent.parent
    mockup = root / "docs" / "design" / "ideas-page"
    listed = subprocess.run(["git", "ls-files", "--", str(mockup)], cwd=root, capture_output=True, text=True)
    names = ([Path(n).name for n in listed.stdout.split()] if listed.returncode == 0 and listed.stdout
             else [p.name for p in mockup.iterdir() if p.is_file()])
    assert sorted(names) == [".gitignore", "README.md", "build.py", "mock.js", "template.html"]


def test_the_back_link_is_inside_the_identity_line():
    """SPEC-0662: no separate back-link row, and no card around the line."""
    html = shipped("index.html")
    drill = re.search(r'<section id="drill" class="hidden">\s*<div class="ident-line">(.*?)</div>\s*<div class="run-body">',
                      html, re.S)
    assert drill and "drill-back" not in html                  # SPEC-0672: the header's link does it


def header_markup():
    return re.search(r'<div class="status">(.*?)</div>\s*<div id="banner"', shipped("index.html"),
                     re.S).group(1)


def test_theme_picker_is_labelled_tall_muted_and_focusable():
    """SPEC-0646: a native select; SPEC-0647: at the right end of the one row, its label visually
    hidden."""
    line = header_markup()
    assert line.rindex("</a>") < line.index('<label class="theme muted"><span class="vh">Theme</span>')
    assert declared(".vh")["position"] == "absolute" and declared(".vh")["width"] == "1px"
    select = re.search(r'<select id="theme" autocomplete="off">(.*?)</select>', line, re.S).group(1)
    assert re.findall(r'<option value="(\w+)">(\w+)</option>', select) == [
        ("auto", "Auto"), ("light", "Light"), ("dark", "Dark")]
    d = declared("#theme")
    assert (d["min-height"], d["font"], d["color"], d["background"], d["border"]) == (
        "44px", "inherit", "var(--muted)", "none", "0")
    assert "appearance" not in d, "the native caret stays"
    assert declared("#theme:focus-visible") == {"outline": "2px solid var(--fg)",
                                                "outline-offset": "-2px"}
    for selectors, decls in css_rules():                 # SPEC-0673: no page puts a box back
        if any("#theme" in part and not part.endswith(" option") for part in selectors):
            assert not {k for k in decls if k.startswith("border") and k != "border-radius"
                        and decls[k] != "0"}, selectors
            assert decls.get("background", "none") == "none", selectors
    assert declared("#theme option") == {"background": "var(--card)", "color": "var(--fg)"}
    assert [s for s, _ in css_rules() if any(p.endswith(" option") and ("#theme" in p or ".top" in p)
                                             for p in s)] == [["#theme option"]]


def test_the_more_below_line_is_hidden_as_its_classes_say():
    """SPEC-0673: `.none` takes no space, `.end` keeps the line's height."""
    line = "body.home #h-pv .ls-more"
    assert declared(f"{line}.none") == {"display": "none"}
    assert declared(f"{line}.end") == {"visibility": "hidden"}
    assert declared(line)["min-height"] == declared(line)["line-height"]


def test_roadmap_blocks_have_a_grey_outline_and_new_ones_stay_dashed():
    """SPEC-0646: `--line` almost vanishes on the dark card."""
    for block in ("road-block", "road-card"):
        assert declared(f"#road-list button.{block}")["border"] == "1.5px solid var(--grey)", block
    assert declared("#road-list button.is-new")["border-style"] == "dashed"


def test_the_live_pill_and_the_links_sit_together():
    """SPEC-0646: only the pill takes the free space. SPEC-0647: Campaigns, then Roadmap."""
    assert "margin-left" not in declared(".navlink")
    assert declared(".live")["margin-left"] == "auto"
    line = header_markup()
    order = [line.index(f'id="{i}"') for i in ("dot", "reason", "live")]
    order += [line.index('<a class="navlink" href="#/">Campaigns</a>'),
              line.index('<a class="navlink" href="#/roadmap">Roadmap</a>'),
              line.index('id="theme"')]
    assert order == sorted(order)
    assert "subline" not in shipped("index.html") + shipped("app.css")


def test_the_data_age_is_a_tooltip_of_the_live_pill():
    """SPEC-0647: shown on hover and keyboard focus only."""
    line = header_markup()
    assert re.search(r'<span id="live"[^>]*tabindex="0" aria-describedby="updated">', line)
    assert re.search(r'<span id="updated" class="tip muted" role="tooltip">', line)
    assert declared(".tip")["display"] == "none" and declared(".tip")["position"] == "absolute"
    for state in ("hover", "focus-visible"):
        assert declared(f".live:{state} + .tip") == {"display": "block"}


def test_the_campaign_page_drawing_replaced_the_time_bar_and_flow_block():
    """SPEC-0648: the old drilldown ids are gone, the drawing sets no style and names no colour."""
    html = shipped("index.html")
    for gone in ("drill-title", "drill-time", "drill-flow"):
        assert f'id="{gone}"' not in html
    assert html.index('src="/flow.js" defer') < html.index('src="/runpage.js" defer') < html.index(
        'src="/runpanels.js" defer') < html.index(
        'src="/runitems.js" defer') < html.index('src="/app.js" defer')
    for name in ("runpage.js", "runpanels.js"):          # SPEC-0650: the chart too
        js = shipped(name)
        assert not re.search(r"\.style\b|[\"']style[\"']|#[0-9a-fA-F]{3,8}\b|rgb\(|hsl\(", js), name


def test_everything_opened_is_in_the_pane():
    """SPEC-0658: the current-run, `All events` and runs cards and the blocks under the drawing
    and the identity line are gone; one control opens all events, from the pane."""
    html, app = shipped("index.html"), shipped("app.js")
    for gone in ("drill-run-card", "drill-run", "drill-tail", "drill-events", "drill-timeline",
                 "drill-runs", "drill-all", "drill-more", "drill-detail"):
        assert f'id="{gone}"' not in html
        assert not re.search(rf"""["'#]{gone}["']""", app), gone
    assert 'id="drill-notes"' in html
    assert app.count('button("All events"') == 1
    assert "timeShares" not in app and ".is-t1" not in shipped("app.css")


def test_first_step_commands_wrap_and_their_panels_grow():
    """SPEC-0869: a long command wraps on a narrow screen, and no fixed height cuts it off."""
    code = declared(".first-step code")
    assert (code["white-space"], code["overflow-wrap"], code["max-width"]) == ("pre-wrap", "anywhere", "100%")
    assert declared("body.home .dock.first") == {"flex": "1 0 auto"}
    assert declared("body.home .none.unstarted")["flex-wrap"] == "wrap"
    assert declared(".road-bare > .first-step")["flex"] == "1 0 100%"


def test_the_story_page_loads_before_app_js_and_sets_no_style():
    """SPEC-0973: `/story.js` is served as JavaScript; neither it nor the document writes a style
    attribute or parses HTML."""
    data, ctype = assets.read_asset("/story.js")
    assert data and ctype == "application/javascript; charset=utf-8"
    html = shipped("index.html")
    assert html.index('src="/story.js" defer') < html.index('src="/app.js" defer')
    assert 'id="story" class="hidden"' in html
    for name in ("story.js", "index.html"):
        assert not re.search(r"""style=|setAttribute\(\s*["']style|innerHTML|outerHTML|insertAdjacentHTML|\.style\b""",
                             shipped(name)), name


def test_the_picture_popup_leaves_pinch_zoom_to_the_browser():
    """SPEC-1005: the viewport meta is as it was, the popup's rules set no `touch-action`, its
    script handles no touch or pointer events, and its colors are the theme's."""
    html = shipped("index.html")
    assert html.count('name="viewport"') == 1
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    assert html.index('src="/picview.js" defer') < html.index('src="/runpanels.js" defer')
    css = re.sub(r"/\*.*?\*/", "", shipped("app.css"), flags=re.S)
    rules = [(sel, body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css) if "picview" in sel]
    assert len(rules) > 5
    assert not [sel for sel, body in rules if "touch-action" in body]
    literal = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(|light-dark\(|\b(white|black)\b")
    assert not [sel for sel, body in rules if literal.search(body)]
    js = shipped("picview.js")
    assert not re.search(r"touch|pointer|\.style\b|[\"']style[\"']", js)
