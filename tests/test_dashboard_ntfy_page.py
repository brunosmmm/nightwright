"""SPEC-0848: the `#/q/<ESC-id>` route in the page's JS (`app.js`, `home.js`) under node, on
the hand-made DOM of `tests/js/fakedom.js`."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/nightwright/agentic/dashboard/static"
FAKEDOM = ROOT / "tests/js/fakedom.js"

PAGE = r"""
const fs = require("fs"), path = require("path");
const [staticDir, fakedom, opts] = process.argv.slice(2);
const o = JSON.parse(opts);
const { Document, Clock } = require(fakedom);
const APP = require(path.join(staticDir, "app.js"));
const IDS = [...fs.readFileSync(path.join(staticDir, "index.html"), "utf8").matchAll(/\bid="([^"]+)"/g)].map((m) => m[1])
  .filter((id) => id !== "h-away"); /* SPEC-0975: without it the load reads no story data */
const settle = () => new Promise((r) => setImmediate(r));
const doc = new Document(IDS);
doc.hidden = false;
doc.frames = [];
const clock = new Clock(Date.parse("2026-11-04T10:00:05Z"));
const snap = (rev, ids, over) => ({
  schema: "nw.dashboard.v1", generated_at: "2026-11-04T10:00:00+00:00", rev,
  health: { runner: { lease: { held: true, pid: 1, host: "box", stale: false, heartbeat_age_s: 1 }, runner_code: { stale: false }, draining: false },
            conductor: { pid: 2, lag: 0 }, stewards: [], herdr_watch: null },
  totals: { active: 0, ready: 0, attention: 0, waiting: 0, backlog: 0, conductor_handling: 0, spend_today_usd: 0 },
  active: [], needs_you: [], recent_events: [],
  inbox: { escalations: ids.map((id) => ({ id, campaign: "C1", spec_id: "SPEC-1", question: "Ship " + id + "?", answerable: true, forms: [], options: [] })), parks: [] },
  ...over,
});
const script = o.snaps.map(([ids, over], i) => snap("r" + i, ids, over));
const location = { hash: o.hash, pathname: "/", search: "" };
const replaced = [], listeners = {};
const env = {
  document: doc, location,
  now: () => clock.now(),
  setTimeout: (f, ms) => clock.setTimeout(f, ms),
  clearTimeout: (id) => clock.clearTimeout(id),
  visibility: () => "visible",
  innerHeight: () => 800, scrollBy: () => {}, onResize: () => {},
  frame: (f) => doc.frames.push(f),
  listen: (name, f) => { listeners[name] = f; },
  storage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  history: { replaceState: (a, b, url) => { replaced.push(url); location.hash = ""; } },
  fetch: async () => {
    const body = script.shift();
    return { status: body ? 200 : 304, headers: { get: () => null }, json: async () => body };
  },
};
const app = APP.createApp(env);
const shown = () => doc.getElementById("h-pv").textContent;
(async () => {
  const out = [];
  const look = () => out.push({ shown: shown(), hash: location.hash, replaced: replaced.length });
  app.start();
  await app.idle(); await settle(); await settle();
  look();
  for (const step of o.then || []) {
    if (step === "poll") { await app.poll(); await settle(); await settle(); }
    else { location.hash = step; listeners.hashchange(); }
    look();
  }
  console.log(JSON.stringify(out));
  process.exit(0);
})();
"""


def page(tmp_path, hash, *snaps, then=()):
    exe = shutil.which("node")
    assert exe, "node is required for the page's JS tests"
    script = tmp_path / "page.js"
    script.write_text(PAGE)
    r = subprocess.run([exe, str(script), str(STATIC), str(FAKEDOM),
                        json.dumps({"hash": hash, "snaps": snaps, "then": list(then)})],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_address_opens_an_open_question_and_drops_the_fragment(tmp_path):
    got, = page(tmp_path, "#/q/ESC-0002", (["ESC-0001", "ESC-0002"], {}))
    assert "Ship ESC-0002?" in got["shown"] and "Ship ESC-0001?" not in got["shown"]
    assert got["hash"] == "" and got["replaced"] == 1


def test_a_closed_question_says_it_is_no_longer_applicable(tmp_path):
    got, = page(tmp_path, "#/q/ESC-0099", (["ESC-0001"], {}))
    assert "No longer applicable" in got["shown"]
    assert got["hash"] == ""


@pytest.mark.parametrize("mark", ["restored", "held"])
def test_an_old_snapshot_without_the_question_leaves_it_to_the_next_one(tmp_path, mark):
    first, then = page(tmp_path, "#/q/ESC-0002",
                       (["ESC-0001"], {mark: True, "saved_at": 1793786400}),
                       (["ESC-0001", "ESC-0002"], {}), then=["poll"])
    assert first["shown"] == "" and first["replaced"] == 0
    assert "Ship ESC-0002?" in then["shown"] and then["replaced"] == 1


def test_an_old_snapshot_with_the_question_opens_it_at_once(tmp_path):
    got, = page(tmp_path, "#/q/ESC-0001",
                (["ESC-0001"], {"restored": True, "saved_at": 1793786400}))
    assert "Ship ESC-0001?" in got["shown"]


def test_a_link_followed_on_a_loaded_page_opens_and_other_addresses_do_not(tmp_path):
    start, link, bad = page(tmp_path, "", (["ESC-0001"], {}),
                            then=["#/q/ESC-0001", "#/q/%E0%A4%A"])
    assert start["shown"] == "" and start["replaced"] == 0
    assert "Ship ESC-0001?" in link["shown"] and link["replaced"] == 1
    assert bad["replaced"] == 1                                  # a malformed id is ignored
