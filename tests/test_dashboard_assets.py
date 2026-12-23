"""SPEC-0413: the asset allowlist and the static checks over the shipped page files."""
import re
from importlib import resources

import pytest

from nightwright.agentic import flow
from nightwright.agentic.dashboard import assets

pytestmark = pytest.mark.fast

EXPECTED_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
FILES = {"index.html": "text/html; charset=utf-8", "app.js": "application/javascript; charset=utf-8",
         "app.css": "text/css; charset=utf-8", "flow.js": "application/javascript; charset=utf-8"}
SVG_NS = "http://www.w3.org/2000/svg"                        # SPEC-0610: createElementNS only


def shipped(name):
    return (resources.files("nightwright.agentic.dashboard") / "static" / name).read_text("utf-8")


def test_read_asset_allow_table():
    for path, name in (("/", "index.html"), ("/app.js", "app.js"), ("/app.css", "app.css"),
                       ("/flow.js", "flow.js")):
        data, ctype = assets.read_asset(path)
        assert data == shipped(name).encode("utf-8") and data
        assert ctype == FILES[name]
    assert set(assets.ROUTES) == {"/", "/app.js", "/app.css", "/flow.js"}


@pytest.mark.parametrize("path", ["/index.html", "/../x", "/app.js?x=1", "/static/app.js", "",
                                  "app.js", "/app.js/", "//app.js", "/App.js", "/app.css#x"])
def test_read_asset_denies_everything_else(path):
    assert assets.read_asset(path) is None


def test_csp_is_one_line_and_exact():
    assert assets.CSP == EXPECTED_CSP and "\n" not in assets.CSP


FORBIDDEN_JS = ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                "new Function", "EventSource", "setInterval", "XMLHttpRequest",
                'setAttribute("style"', "setAttribute('style'"]


@pytest.mark.parametrize("name", ["app.js", "flow.js"])
def test_app_js_forbidden_tokens(name):
    js = shipped(name)
    assert [t for t in FORBIDDEN_JS if t in js] == []
    assert not re.search(r"""setAttribute\(\s*["'](href|src|action)["']""", js)


def test_no_external_urls_in_any_file():
    for name in FILES:
        text = shipped(name)
        if name == "flow.js":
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
    """SPEC-0611: the flow card sits before the current run; its figures are 10 units."""
    html = shipped("index.html")
    assert html.index('id="drill-state"') < html.index('id="drill-flow"') \
        < html.index('id="drill-run"')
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
    """SPEC-0635: nothing scrolls sideways at 360 px; long ids, titles and reasons wrap."""
    html = shipped("index.html")
    assert '<div id="road-list"></div>' in html and "road-scroll" not in html
    assert declared("#road-list")["overflow-wrap"] == "anywhere"
    assert declared(".road-row")["flex-wrap"] == "wrap"
    assert declared(".road-row")["min-width"] == "0"
    for selectors, decls in road_rules():
        assert not {"overflow", "overflow-x", "white-space", "text-overflow"} & set(decls), selectors


def test_roadmap_links_are_tall_focusable_and_use_tokens():
    """SPEC-0635/0636: rows and the campaign link are 44 px targets with a focus outline, and an
    open row differs by shape, not color; colors come from the SPEC-0620 variables."""
    for target in ("button.road-row", ".road-details button.camp"):
        assert declared(target)["min-height"] == "44px", target
        assert declared(f"{target}:focus-visible")["outline"].endswith("var(--fg)"), target
    assert declared('button.road-row[aria-expanded="false"]::before')["content"] == '"\u25b8"'
    assert declared('button.road-row[aria-expanded="true"]::before')["content"] == '"\u25be"'
    assert not declared("button.road-row .road-id")
    assert declared(".road-details")["overflow-wrap"] == "anywhere"
    for scroller in ("#road", ".top"):
        assert declared(scroller)["overflow-anchor"] == "none", scroller
    assert 'id="topbar" class="top"' in shipped("index.html")
    for selectors, decls in road_rules():
        for prop in {"color", "background", "fill", "stroke"} & set(decls):
            assert re.fullmatch(r"var\(--[a-z][a-z0-9-]*\)|none|inherit", decls[prop]), (selectors, prop)


def test_roadmap_actions_are_tall_focusable_and_wrap():
    """SPEC-0637: the action buttons are 44 px targets with a focus outline and wrap at 360 px."""
    button = declared(".road-act button")
    assert button["min-height"] == "44px" and button["max-width"] == "100%"
    assert button["overflow-wrap"] == "anywhere"
    assert declared(".road-act button:focus-visible")["outline"].endswith("var(--fg)")
    assert declared(".road-choices")["flex-wrap"] == "wrap"
    assert declared(".road-act")["min-width"] == "0"


def test_the_roadmap_diagram_is_gone():
    """SPEC-0635: no diagram rule, renderer or container is left."""
    gone = r"road-(graph|scroll|node|box|edge|arrow|head|status|cycle|cycles|external|member|bar|project|legend|caption)\b"
    for name in ("app.css", "app.js", "flow.js", "index.html"):
        assert not re.search(gone, shipped(name)), name
    assert "renderRoadmap(doc, graph" not in shipped("flow.js")


def test_home_sections_order_and_closed_strip():
    """SPEC-0621: status line, spend, Needs you, In flight, delivered strip, footer."""
    html = shipped("index.html")
    main = html[html.index('<main id="main">'):html.index("</main>")]
    ids = re.findall(r'\bid="([^"]+)"', main)
    assert ids == ["main", "statusline", "spend", "needs", "agg-link", "flow", "done-card",
                   "done-summary", "done", "foot", "health", "events"]
    assert main.split("\n")[1].strip().startswith('<p id="statusline"')
    strip = re.search(r'<details id="done-card"[^>]*>', main).group(0)
    assert not re.search(r"\bopen\b", strip)
    assert '<footer id="foot">' in main
    assert "<h2>Counts</h2>" not in main and "<h2>Active</h2>" not in main


def test_home_footer_is_quiet_and_row_graphs_are_capped():
    """SPEC-0621: no card look on the footer; a full-width row does not enlarge the graph."""
    foot = declared("#foot")
    assert foot["color"] == "var(--muted)" and foot["font-size"] == "0.85rem"
    assert foot["border-top"] == "1px solid var(--line)"
    assert "background" not in foot and "border" not in foot
    assert declared(".flight-row .flow-graph")["max-width"] == "28rem"


def test_index_html_has_no_inline_code():
    html = shipped("index.html")
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S):
        assert "src=" in m.group(1) and m.group(2).strip() == ""
    assert "<style" not in html
    assert not re.search(r"\sstyle\s*=", html)
    assert not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    assert 'href="/app.css"' in html
    assert html.index('src="/flow.js" defer') < html.index('src="/app.js" defer')


def test_css_layout_rules():
    css = shipped("app.css")
    for m in re.finditer(r"(?<![-\w])(min-width|width)\s*:\s*(\d+(?:\.\d+)?)px", css):
        assert float(m.group(2)) <= 360, m.group(0)
    assert re.search(r"overflow-wrap\s*:\s*anywhere", css)
    assert re.search(r"min-height\s*:\s*44px", css)
    assert re.search(r"@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)", css)
    assert "url(" not in css
