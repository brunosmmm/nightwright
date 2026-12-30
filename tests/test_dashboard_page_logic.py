"""SPEC-0413: the gate's entry to the page's node tests (pytest does not run `.js` files).
Runs `node --test tests/js/page_logic.test.js` with the real snapshot builder's output on the
SPEC-0401 fixture handed over as JSON. Imports `assets` and names `app.js`, `fakedom.js` and
`page_logic.test.js` below, so `affected_tests.py` selects this file when `assets.py`, a file
under `static/` or a file under `tests/js/` changes."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from identity_fixtures import Store
from fixtures.dashboard_data import (DRILL, LEAN, seed, seed_artifacts, seed_drill, seed_flow,
                                     seed_roadmap)
from nightwright.agentic import followups as FU
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic.dashboard import assets
from nightwright.agentic.dashboard import campaign as CP
from nightwright.agentic.dashboard import roadmap as ROAD
from nightwright.agentic.dashboard import snapshot as SN
from test_dashboard_assets import css_rules, declared
from waits import WAIT_S
import pytest

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
NODE_TESTS = ("page_logic.test.js", "fakedom.js")          # tests/js/
RUNPAGE_SOURCE = "runpage.js"                               # SPEC-0648
PAGE_SOURCE = "app.js"                                      # .../dashboard/static/
FLOW_SOURCE = "flow.js"                                     # SPEC-0610, beside it
LANES_SOURCE = "lanes.js"                                   # SPEC-0638
NAMES_SOURCE = "worknames.js"                               # SPEC-0692
IDEAS_SOURCE = "ideas.js"                                   # SPEC-0780
READER_SOURCE = "ideas_reader.js"                           # SPEC-0790
NODE_DRIVERS = ("tests/test_dashboard_page_logic.py", "tests/test_dashboard_page.py")


def roadmap_fixture(cfg):
    """The endpoint's document and `nw queue roadmap`'s text of it; `full` adds a row with every
    optional field, so the page's words are held to the CLI's for each."""
    doc = json.loads(ROAD.build(cfg).body)
    full = json.loads(json.dumps(doc))
    nested = RV._row("SPEC-0998", key="Meta-Tools/SPEC-0998", state="QUEUED", spec_status="accepted")
    full["sections"][0]["rows"].append(RV._row(
        "SPEC-0999", key="other/SPEC-0999", spec_status="in-progress", campaign="SPEC-0999-x", state="MERGED",
        project="other", frees=2, also_needs=["SPEC-0001", "SPEC-0002"], cycle=["SPEC-0003"],
        park_reason="budget_cap", hold="held by human: wait", blocked_by=["a", "b"],
        ticked_not_closed=True, parts={"finished": 1, "rejected": 1, "total": 3, "closable": False}, note="campaign merged",
        children=[nested]))
    full["summary"].update(queued=0, ideas=None)
    return {"doc": doc, "lines": RV.text_lines(doc), "full": full, "full_lines": RV.text_lines(full)}


def mapped_fixture(root):
    """SPEC-0690: two projects and more from the real builder: a wait across projects, a wait
    between two epics, an outbox epic, an internal epic whose only member is a Breakdown idea, an
    internal epic with an outbox child in boardwright, and an epic in a project that has nothing
    else."""
    store = Store(root)
    boardwright = store.outbox / "boardwright"
    store.spec("BOARDWRIGHT-0001", where=boardwright, title="Board base")
    store.spec("BOARDWRIGHT-0002", where=boardwright, title="Board child", parent="SPEC-0100",
               depends_on=["BOARDWRIGHT-0001"])
    store.spec("BOARDWRIGHT-0003", where=boardwright, title="Board after",
               depends_on=["BOARDWRIGHT-0002"])
    store.spec("BOARDWRIGHT-0004", where=boardwright, title="Held from afar")
    store.spec("BOARDWRIGHT-0005", where=boardwright, title="Board epic", kind="epic")
    store.spec("JEROME-0001", where=store.outbox / "jerome", title="Jerome epic", kind="epic")
    store.spec("SPEC-0100", title="Shared epic", kind="epic")
    store.spec("SPEC-0101", title="Waits across", depends_on=["BOARDWRIGHT-0001"])
    store.spec("SPEC-0103", title="Middle", depends_on=["SPEC-0101"])
    store.spec("SPEC-0104", title="Last", depends_on=["SPEC-0103"])
    store.spec("SPEC-0105", title="Waits afar", depends_on=["BOARDWRIGHT-0004"])
    store.spec("SPEC-0110", title="First epic", kind="epic")
    store.spec("SPEC-0111", title="Second epic", kind="epic", depends_on=["SPEC-0110"])
    store.epic("SPEC-0120", "existing IDEA-2010", title="Breakdown epic")
    store.idea("IDEA-2010", after="IDEA-2011", title="Only in a breakdown")
    store.idea("IDEA-2011", title="Waited for")
    store.spec("SPEC-0130", title="Alone")
    doc = json.loads(ROAD.build(store.cfg).body)
    assert "map" in doc, "the map failed to build"
    return doc


def ideas_fixture(root):
    """SPEC-0706: from the real builder: open ideas without a spec (more than a page, some
    explored, some follow-ups), a project with only ideas, one with only follow-ups, an idea chain
    of no epic and one in an epic."""
    store = Store(root)
    store.spec("SPEC-0130", title="Alone")

    def idea(iid, **kw):
        store.idea(iid, **{"project": "Meta-Tools", **kw})

    for n in range(17):
        idea(f"IDEA-{3001 + n}", created=f"2026-12-{1 + n:02d}", title=f"Noted thought {n + 1}")
    idea("IDEA-3050", created="2026-11-02", title="Looked into gliders", explored="1")
    idea("IDEA-3051", created="2026-11-01", state="INCUBATE", title="Incubating kites")
    for n in range(3):
        idea(f"IDEA-{3060 + n}", created="2026-11-03", title=f"{FU.MARKER} tidy part {n + 1}",
             origin=f"review-leftover {n + 1:012x}",
             **({"explored": "1"} if n == 2 else {}))           # explored, yet only a follow-up
    idea("IDEA-3100", title="Chain root")
    idea("IDEA-3101", after="IDEA-3100", title="Chain middle")
    idea("IDEA-3102", after="IDEA-3101", title="Chain end")
    store.epic("SPEC-0120", "existing IDEA-3110", title="Idea epic")
    idea("IDEA-3110", after="IDEA-3111", title="Only in a breakdown")
    idea("IDEA-3111", title="Waited for")
    idea("IDEA-3200", title="Quill one", project="quill")
    idea("IDEA-3201", title="Quill two", project="quill")
    idea("IDEA-3300", title=f"{FU.MARKER} vellum", project="vellum",
         origin="review-leftover 00000000000f")
    doc = json.loads(ROAD.build(store.cfg).body)
    assert "map" in doc, "the map failed to build"
    return doc


def test_page_logic_under_node(tmp_path):
    node = shutil.which("node")
    assert node, "node is required to run tests/js/page_logic.test.js (the page's JS logic tests)"
    assert assets.read_asset("/app.js") is not None
    doc = SN.build(seed(tmp_path)["cfg"])
    fixture = tmp_path / "snapshot.json"
    flows = SN.build(seed_flow(tmp_path / "flow")["cfg"])            # SPEC-0610
    roadmap = roadmap_fixture(seed_roadmap(tmp_path / "road")["cfg"])     # SPEC-0635
    roadmap["mapped"] = mapped_fixture(tmp_path / "mapped")               # SPEC-0690
    roadmap["ideas"] = ideas_fixture(tmp_path / "ideas")                  # SPEC-0706
    fixture.write_text(json.dumps({"roadmap": roadmap,
                                   "snapshot": doc, "flow_snapshot": flows,
                                   "drill": CP.build(seed_drill(tmp_path / "drill")["cfg"], DRILL),
                                   "lean": CP.build(seed_artifacts(tmp_path / "lean")["cfg"],
                                                    LEAN)},                  # SPEC-0613
                                  default=str))
    if keep := os.environ.get("NW_DASH_KEEP"):
        shutil.copy(fixture, keep)
    env = {"NW_DASH_FIXTURE": str(fixture), "PATH": str(Path(node).parent)}
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / NODE_TESTS[0])], cwd=ROOT,
                       env=env, capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test {NODE_TESTS[0]} failed:\n{r.stdout}\n{r.stderr}"
    assert re.search(r"skipped\s+0\b", r.stdout), "the real-snapshot test must run, not skip"


def test_runpage_under_node():
    """SPEC-0648: the campaign page's model and drawing."""
    node = shutil.which("node")
    assert node, "node is required to run tests/js/runpage.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "runpage.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test runpage.test.js failed:\n{r.stdout}\n{r.stderr}"


def test_ideas_under_node():
    """SPEC-0780: the ideas page's rules and view (static/ideas.js, tests/js/ideas.test.js)."""
    node = shutil.which("node")
    assert node, "node is required to run tests/js/ideas.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "ideas.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test ideas.test.js failed:\n{r.stdout}\n{r.stderr}"


def test_ideas_reader_under_node():
    """SPEC-0790: one idea in full (static/ideas_reader.js, tests/js/ideas_reader.test.js)."""
    node = shutil.which("node")
    assert node, "node is required to run tests/js/ideas_reader.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "ideas_reader.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test ideas_reader.test.js failed:\n{r.stdout}\n{r.stderr}"


def test_pictures_under_node():
    """SPEC-0796: the pictures of a spec or idea (static/pictures.js, tests/js/pictures.test.js)."""
    node = shutil.which("node")
    assert node, "node is required to run tests/js/pictures.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "pictures.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test pictures.test.js failed:\n{r.stdout}\n{r.stderr}"


def test_runpanels_under_node():
    """SPEC-0650: the time chart's and findings pane's models and the chart."""
    node = shutil.which("node")
    assert node, "node is required to run tests/js/runpanels.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "runpanels.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test runpanels.test.js failed:\n{r.stdout}\n{r.stderr}"


def test_picview_under_node():
    """SPEC-1005: the picture popup: fit and full size, stepping, closing, history and focus."""
    node = shutil.which("node")
    assert node, "node is required to run tests/js/picview.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "picview.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test picview.test.js failed:\n{r.stdout}\n{r.stderr}"


def test_overlay_edges_and_empty_nodes_are_styled():
    """SPEC-0615: the classes the node tests check do something: an overlay edge and its
    arrowhead are hidden until shown, and an empty node is dimmed."""
    for part in (".flow-edge", ".flow-arrow"):
        assert declared(f"{part}.is-overlay")["display"] == "none", part
        assert declared(f"{part}.is-overlay.is-shown")["display"] == "inline", part
    assert 0 < float(declared(".flow-node.is-empty")["opacity"]) < 1


def test_row_titles_are_clamped_and_wrap_below_the_id():
    """SPEC-0627: a long title is cut by CSS only, and the row wraps when it does not fit."""
    title = declared(".row-title")
    assert title["overflow"] == "hidden" and title["overflow-wrap"] == "anywhere"
    assert int(title["-webkit-line-clamp"]) > 0
    assert declared(".row-head")["flex-wrap"] == "wrap"


def test_roadmap_titles_numbers_headings_and_selector_are_styled():
    """SPEC-0690: two-line titles, numbers that break only between their halves, headings sticky
    above 760 px, and the native select shown only below."""
    title = declared(".road-block .road-title")
    assert (title["-webkit-line-clamp"], title["overflow"]) == ("2", "hidden")
    assert declared(".road-no")["white-space"] == "nowrap"
    css = (ROOT / "src/nightwright/agentic/dashboard/static/app.css").read_text(encoding="utf-8")
    wide, phone = css.split("@media (max-width: 760px) {")
    phone = phone[:phone.index("\n}\n")]
    assert ".road-group-head { position: sticky;" in wide and ".road-pick { display: none;" in wide
    for rule in (".road-group-head { position: static; }", ".road-pick { display: block; }",
                 ".road-tabs { display: none; }"):
        assert rule in phone


PROJECT_COLORS = (("145a5e", "96dee5"), ("394183", "8296dc"), ("481200", "efc0a6"),
                  ("3f4205", "e7f7aa"), ("056ea3", "71c0fb"), ("5b224b", "d5a1c8"),
                  ("6a6c6f", "99999a"), ("142030", "e4f0fe"))   # docs/design/project-identity


def test_each_project_tag_class_takes_its_slots_color():
    """SPEC-0690: the roadmap's tag is SPEC-0692's `.pj`: `pj-sN` is slot N-1's color, in the
    mockup's order, with `--card` text; without a slot the roadmap draws it on `--fg`."""
    root = declared(":root")
    for slot, (light, dark) in enumerate(PROJECT_COLORS, 1):
        assert root[f"--pj-{slot}"] == f"light-dark(#{light}, #{dark})", slot
        assert declared(f".pj-s{slot}")["background"] == f"var(--pj-{slot})", slot
    assert declared("#road .pj-none")["background"] == "var(--fg)"
    assert declared(".pj")["color"] == "var(--card)"


def test_roadmap_blockers_and_idea_blocks_are_styled():
    """SPEC-0690: a blocker has a thicker border and heavy `--fg` lines, the others are `--grey`,
    and an idea block is `--bg` with a dotted grey border."""
    block = declared("#road-list button.road-block")
    assert block["border"] == "1.5px solid var(--grey)"
    assert declared("#road-list button.road-block.is-blocker")["border-width"] == "3px"
    idea = declared("#road-list button.road-block.is-idea")
    assert (idea["background"], idea["border"]) == ("var(--bg)", "1.5px dotted var(--grey)")
    assert declared(".road-lines path")["stroke"] == "var(--grey)"
    assert declared(".road-lines path.is-heavy")["stroke"] == "var(--fg)"


def test_the_sticky_header_is_opaque_and_above_the_page():
    """SPEC-0618: without a z-index, later translucent elements paint over the header."""
    top = declared(".top")
    assert top["position"] == "sticky" and int(top["z-index"]) > 0
    assert top["background"] == "var(--bg)"
    assert top["border-bottom"] == "1px solid var(--line)"


def test_the_full_view_keeps_its_untaken_dashes():
    """SPEC-0616: an edge not yet taken is dashed in the full view (SPEC-0640: the home page
    draws no graph)."""
    assert declared(".flow-edge.is-untaken")["stroke-dasharray"] == "3 3"


def test_the_full_flow_graph_scrolls_in_its_box_at_full_width():
    """SPEC-0615: the graph scrolls inside `.flow-scroll`, never the page, and nothing caps the
    width of the full view's svg."""
    box = declared(".flow-scroll")
    assert box["overflow-x"] == "auto" and box["max-width"] == "100%"
    for selectors, decls in css_rules():
        if any(".flow-full" in s and ".flow-graph" in s for s in selectors) or ".flow-graph" in selectors:
            assert "max-width" not in decls, selectors


@pytest.mark.integration
@pytest.mark.parametrize("source,drivers", [(PAGE_SOURCE, NODE_DRIVERS),
                                            (FLOW_SOURCE, NODE_DRIVERS[:1]),
                                            (LANES_SOURCE, NODE_DRIVERS[:1]),
                                            (RUNPAGE_SOURCE, NODE_DRIVERS[:1]),
                                            ("runpanels.js", NODE_DRIVERS[:1]),
                                            (NAMES_SOURCE, NODE_DRIVERS[:1]),
                                            ("runitems.js", ("tests/test_dashboard_run_items.py",)),
                                            ("theme.js", ("tests/test_dashboard_theme.py",))])
def test_an_app_js_edit_selects_the_node_driving_tests(source, drivers):
    r = subprocess.run([sys.executable, "tools/affected_tests.py", "--changed",
                        f"src/nightwright/agentic/dashboard/static/{source}", "--json"],
                       cwd=ROOT, capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, r.stderr
    sel = json.loads(r.stdout)
    assert sel["full"] or set(drivers) <= set(sel["tests"]), sel


def test_roadmap_idea_grid_and_card_title_are_clamped():
    """SPEC-0706: five idea blocks a row, one on a phone, each title two lines; the card's title
    three."""
    css = assets.read_asset("/app.css")[0].decode()
    assert declared(".road-idea .road-title")["-webkit-line-clamp"] == "2"
    assert declared(".road-tip > .road-tip-title")["-webkit-line-clamp"] == "3"
    wide, phone = css.split("@media (max-width: 760px) {", 1)
    assert re.search(r"\.road-idea-grid \{[^}]*grid-template-columns: repeat\(5, minmax\(0, 1fr\)\)", wide)
    assert ".road-idea-grid { grid-template-columns: minmax(0, 1fr); }" in phone
    assert declared(".road-idea-grid.hidden")["display"] == "none"


def test_idea_queue_entry_card_and_buttons_are_styled():
    """SPEC-0717: the entry button has no box of its own and fills the entry; the card's buttons
    are 44 px targets that wrap; none of it needs hover."""
    entry = declared("#road-list button.road-idea-open")
    assert (entry["border"], entry["background"], entry["padding"]) == ("0", "none", "0")
    assert (entry["width"], entry["height"], entry["min-height"]) == ("100%", "100%", "44px")
    for selector in ("#road-list button.road-idea-close", ".road-act button"):
        rule = declared(selector)
        assert (rule["min-height"], rule["min-width"]) == ("44px", "44px"), selector
    assert declared(".road-idea-card")["overflow-wrap"] == "anywhere"
    assert declared(".road-act button")["overflow-wrap"] == "anywhere"
    hovers = [s for selectors, decls in css_rules() for s in selectors
              if ":hover" in s and "display" in decls and re.search("road-(idea|act)", s)]
    assert not hovers


def test_map_view_under_node():
    """SPEC-0800: the system map view (static/map_view.js, tests/js/map_view.test.js)."""
    node = shutil.which("node")
    assert node, "node is required to run tests/js/map_view.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "map_view.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"node --test map_view.test.js failed:\n{r.stdout}\n{r.stderr}"


def test_a_parked_cards_current_step_dot_is_amber():
    """SPEC-0816: the running card's dot is `--c-ok`; the parked one takes `--c-wait`."""
    assert declared("body.home .it.parked .steps u.c") == {"border-color": "var(--c-wait)"}


def test_map_code_text_is_styled():
    """SPEC-0815 AC4: backtick text looks like the reader's code, and in a box its rule wins over
    the one for the file name."""
    code = declared("#ideas code.in")
    assert code == {"font-family": "ui-monospace, monospace", "font-size": ".88em", "background": "var(--bg)",
                    "border-radius": "4px", "padding": ".08em .3em", "color": "inherit"}
    boxed = declared("#ideas .bx code.in")      # one class more than `#ideas .bx code`, so it wins
    assert declared("#ideas .bx code")["color"] == "var(--muted)"
    assert (boxed["font-size"], boxed["background"], boxed["color"]) == (".88em", "var(--card)", "inherit")
    assert declared("#ideas .bx.ent ul code.in") == {"background": "var(--bg)"}
