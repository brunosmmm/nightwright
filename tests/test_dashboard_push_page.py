"""SPEC-0836: `push.js` and `sw.js` under node with stubbed browser APIs."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.fast

STATIC = Path(__file__).resolve().parents[1] / "src/nightwright/agentic/dashboard/static"

PAGE = r"""
const vm = require("vm"), fs = require("fs");
const o = JSON.parse(process.argv[2]), log = [], banner = {textContent: "", hidden: true,
  classList: {toggle(c, v) { banner.hidden = v; }}};
let click, sub = null;
const btn = {hidden: true, title: "", attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
  addEventListener(n, f) { click = f; }};
const mk = () => ({endpoint: "https://fcm.googleapis.com/x",
  toJSON() { return {endpoint: this.endpoint, keys: {}}; },
  unsubscribe() { log.push(["browser-unsubscribe"]); sub = null; return Promise.resolve(true); }});
if (o.subscribed) sub = mk();
const reg = {pushManager: {getSubscription: () => Promise.resolve(sub),
  subscribe(a) { log.push(["browser-subscribe", Array.from(a.applicationServerKey),
    a.userVisibleOnly]); sub = mk(); return Promise.resolve(sub); }}};
const g = {
  document: {getElementById: (i) => i === "push-btn" ? btn : banner,
    querySelector: () => ({content: "CSRF"})},
  navigator: {userAgent: o.ua || "Linux", platform: "", maxTouchPoints: 0, standalone: o.standalone,
    serviceWorker: {register(p) { log.push(["register", p]); return Promise.resolve(reg); },
      ready: Promise.resolve(reg), getRegistration: () => Promise.resolve(reg)}},
  Notification: {requestPermission: () => Promise.resolve(o.permission || "granted")},
  fetch(url, init) {
    if (init) log.push(["post", url, init.headers["X-NW-CSRF"], JSON.parse(init.body)]);
    const ok = !(init && o.refuse);
    return Promise.resolve({ok, status: ok ? 200 : 409, json: () => Promise.resolve(init
      ? (ok ? {ok: true} : {error: "phone push is off"})
      : {enabled: o.enabled !== false, public_key: "AQID",
         secure_url: o.secure_url === undefined ? "https://box.ts.net:8792" : o.secure_url,
         reason: o.reason || null})});
  },
  atob: (s) => Buffer.from(s, "base64").toString("binary"), Uint8Array,
  setTimeout: () => 1, clearTimeout() {},
};
g.window = {isSecureContext: o.secure !== false, PushManager: function () {},
  matchMedia: () => ({matches: false})};
vm.runInNewContext(fs.readFileSync(o.file, "utf8"), g);
const tick = () => new Promise((r) => setImmediate(r));
(async () => {
  await tick(); await tick();
  const before = {hidden: btn.hidden, pressed: btn.attrs["aria-pressed"]};
  for (let i = 0; i < (o.clicks || 0); i++) { click(); for (let j = 0; j < 20; j++) await tick(); }
  console.log(JSON.stringify({before, log, pressed: btn.attrs["aria-pressed"],
    banner: banner.textContent, note: g.window.nwPushNote || ""}));
})();
"""

WORKER = r"""
const vm = require("vm"), fs = require("fs");
const o = JSON.parse(process.argv[2]), on = {}, log = [];
const self = {addEventListener: (n, f) => { on[n] = f; },
  registration: {showNotification(t, opt) { log.push(["show", t, opt.tag, opt.renotify]);
    return Promise.resolve(); }},
  clients: {matchAll: () => Promise.resolve(o.open ? [{focus() { log.push(["focus"]); }}] : []),
    openWindow(u) { log.push(["open", u]); }}};
vm.runInNewContext(fs.readFileSync(o.file, "utf8"), {self});
(async () => {
  let wait;
  const e = {waitUntil(p) { wait = p; }, notification: {close() { log.push(["close"]); }},
    data: {json() { if (o.payload === undefined) throw new Error("no data"); return o.payload; }}};
  on[o.event](e);
  await wait;
  console.log(JSON.stringify(log));
})();
"""


def node(tmp_path, harness, name, **opts):
    exe = shutil.which("node")
    assert exe, "node is required for the page's JS tests"
    script = tmp_path / "harness.js"
    script.write_text(harness)
    r = subprocess.run([exe, str(script), json.dumps({"file": str(STATIC / name), **opts})],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def page(tmp_path, **opts):
    return node(tmp_path, PAGE, "push.js", **opts)


def test_button_hidden_unless_push_is_enabled(tmp_path):
    assert page(tmp_path, enabled=False)["before"]["hidden"] is True
    assert page(tmp_path)["before"] == {"hidden": False, "pressed": "false"}
    assert page(tmp_path, subscribed=True)["before"]["pressed"] == "true"


def test_tap_subscribes_this_device(tmp_path):
    out = page(tmp_path, clicks=1)
    assert out["log"] == [
        ["register", "/sw.js"], ["browser-subscribe", [1, 2, 3], True],
        ["post", "/api/push/subscribe", "CSRF",
         {"subscription": {"endpoint": "https://fcm.googleapis.com/x", "keys": {}}}]]
    assert out["pressed"] == "true" and "on for this device" in out["banner"]


def test_tap_unsubscribes_this_device(tmp_path):
    out = page(tmp_path, subscribed=True, clicks=1)
    assert out["log"] == [
        ["post", "/api/push/unsubscribe", "CSRF",
         {"endpoint": "https://fcm.googleapis.com/x"}], ["browser-unsubscribe"]]
    assert out["pressed"] == "false"


def test_a_refused_subscribe_is_undone_and_said(tmp_path):
    out = page(tmp_path, clicks=1, refuse=True)
    assert out["log"][-1] == ["browser-unsubscribe"]
    assert out["pressed"] == "false" and "phone push is off" in out["banner"]


def test_blocked_permission_subscribes_nothing(tmp_path):
    out = page(tmp_path, clicks=1, permission="denied")
    assert out["log"] == [] and "blocked" in out["banner"]


def test_plain_http_shows_the_secure_url(tmp_path):
    out = page(tmp_path, secure=False, clicks=1)
    assert out["log"] == [] and "https://box.ts.net:8792" in out["banner"]
    assert out["note"] == out["banner"]                 # app.js keeps it in the banner
    out = page(tmp_path, secure=False, clicks=1, secure_url=None, reason="no certificate")
    assert "no certificate" in out["banner"]


def test_ios_outside_the_home_screen(tmp_path):
    out = page(tmp_path, clicks=1, ua="iPhone")
    assert out["log"] == [] and "home screen" in out["banner"]
    assert page(tmp_path, clicks=1, ua="iPhone", standalone=True)["pressed"] == "true"


@pytest.mark.parametrize("payload,title", [
    ({"v": 1, "waiting": 2, "stuck": False}, "nightwright: 2 decision(s) waiting"),
    ({"v": 1, "waiting": 0, "stuck": True}, "nightwright: the queue is stuck"),
    ({"v": 1, "waiting": 1, "stuck": True},
     "nightwright: 1 decision(s) waiting; the queue is stuck"),
    ({"v": 1, "waiting": 0, "stuck": False}, "nightwright: test notification"),
    (None, "nightwright: test notification"),
])
def test_notification_texts(tmp_path, payload, title):
    opts = {} if payload is None else {"payload": payload}
    assert node(tmp_path, WORKER, "sw.js", event="push", **opts) == [
        ["show", title, "nightwright", True]]


@pytest.mark.parametrize("count", [1, 3])
def test_mail_notification_has_no_tag_so_notices_stack(tmp_path, count):
    out = node(tmp_path, WORKER, "sw.js", event="push", payload={"v": 1, "mail": count})
    assert out == [["show", f"nightwright: {count} new message(s)", None, None]]


def test_click_focuses_or_opens_the_page(tmp_path):
    assert node(tmp_path, WORKER, "sw.js", event="notificationclick", open=True) == [
        ["close"], ["focus"]]
    assert node(tmp_path, WORKER, "sw.js", event="notificationclick", open=False) == [
        ["close"], ["open", "/"]]
