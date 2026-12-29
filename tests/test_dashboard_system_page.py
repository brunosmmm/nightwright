"""SPEC-0903: the System page's files (static/system.js, app.js, app.css) and its behavior under
node (tests/js/system_page.test.js, on tests/js/fakedom.js)."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from test_dashboard_assets import declared, shipped
from waits import WAIT_S

from nightwright.agentic.dashboard import assets

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
REASONS = ("limit", "slot", "merge", "restart", "temp", "parked", "after", "other")


def media(query):
    """The body of the System page's `@media (query)` block of app.css."""
    own = shipped("app.css").split("SPEC-0903: the System page")[1].split("SPEC-0780: the ideas")[0]
    return own.split(f"@media ({query}) {{")[1].split("\n}")[0]


def test_system_js_is_served_and_the_header_links_to_the_page():
    assert "/system.js" in assets.ROUTES
    data, ctype = assets.read_asset("/system.js")
    assert data == shipped("system.js").encode("utf-8") and ctype.startswith("application/javascript")
    html = shipped("index.html")
    assert re.search(r'<a id="system-link" class="navlink" href="#/system">System</a>', html)
    assert html.index('href="#/ideas">Ideas') < html.index('href="#/system">System')
    assert html.index('src="/system.js" defer') < html.index('src="/app.js" defer')
    assert '<section id="system" class="hidden"' in html
    assert 'require("./system.js")' in shipped("app.js")


def test_css_gives_the_reason_colors_in_light_and_dark():
    css = shipped("app.css")
    for key in REASONS:
        assert re.search(rf"--s-{key}: light-dark\(#[0-9a-f]{{6}}, #[0-9a-f]{{6}}\)", css), key
        assert f"var(--s-{key})" in css


def test_css_colors_the_swatches_the_chart_and_each_lane():
    for key in REASONS:
        assert declared(f".s-{key}")["color"] == f"var(--s-{key})", key
    assert declared("#system .part")["fill"] == "currentColor"
    assert declared(".sys-sw")["background"] == "currentColor"
    assert declared(".sys-sw.off") == {"border": "2px solid currentColor", "background": "none"}
    for lane, token in (("limit", "--s-limit"), ("restart", "--s-restart"), ("main", "--c-fail"),
                        ("mach", "--c-queue"), ("set", "--fg")):
        assert declared(f"#system .lane-{lane} .v")["fill"] == f"var({token})", lane
    assert "fill" not in declared("#system .per .v")        # the lane gives the color


def test_css_lays_the_page_out_for_a_desktop_and_a_phone_and_no_other():
    wide, phone = media("min-width: 60rem"), media("max-width: 59.99rem")
    assert re.search(r"body\.system \{[^}]*height: 100vh; overflow: hidden", wide)
    assert re.search(r"body\.system #system \{[^}]*grid-template-columns: minmax\(0, 1fr\) 23rem", wide)
    assert re.search(r"body\.system \.sys-panel \{[^}]*overflow: auto", wide)
    assert re.search(r"body\.system \.sys-panel\.sel \{[^}]*position: fixed;[^}]*bottom: 0", phone)
    for block in (wide, phone):                 # every rule is this page's only
        assert all(s.strip().startswith("body.system ") or s.strip() == "body.system"
                   for sel in re.findall(r"([^{}]+)\{", block) for s in sel.split(","))
    assert declared("#system.hidden")["display"] == "none"


def test_the_page_under_node():
    node = shutil.which("node")
    assert node, "node is required to run tests/js/system_page.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "system_page.test.js")],
                       cwd=ROOT, capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test system_page.test.js failed:\n{r.stdout}\n{r.stderr}"
