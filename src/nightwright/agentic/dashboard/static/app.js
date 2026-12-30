"use strict";
/* SPEC-0413: the dashboard phone page. Polls GET /api/snapshot every 15 s with If-None-Match,
   pauses while the tab is hidden, and derives ages from the server's clock. (SPEC-0402) When
   env.live is set it reads GET /api/stream through fetch(); polling is the fallback.
   (SPEC-0428) No token: loopback needs no login, the tailnet is gated by whois server side; a
   #token= fragment from an old bookmark is removed and ignored. Writes carry the page's CSRF
   value (env.csrf(), the <meta name="nw-csrf"> the server fills in) as X-NW-CSRF.
   (SPEC-0429) The inbox answers escalations: choose / text / override -> plan -> confirm ->
   answer. (SPEC-0430) #/c/<cid> is a campaign drilldown with a live run tail.
   (SPEC-0635, SPEC-0638) #/roadmap shows the unfinished work in lanes by project (SPEC-0690) from GET /api/roadmap, fetched only while
   open. Selecting one opens a panel, and a refresh patches what is shown by row `key`.
   (SPEC-0614) #/flow[/<project>[/<since>[/<until>]]] lays GET /api/flow/aggregate over the full
   flow graph, read when opened, filtered or refreshed.
   (SPEC-0433) Its timeline is the campaign story: collapsible loop/phase groups, one line per
   run, gate, review round or rebase; a tap opens a line's details and raw events, and a
   "raw" button shows every raw ledger event.
   (SPEC-0434) Every request is bounded by a timeout; an answered escalation leaves the inbox at
   once; a `bad_csrf` refreshes the page's CSRF value from `/` (a plan is retried once, an answer
   is re-planned and confirmed again); a poll that succeeds while the stream is down reopens it;
   the chip reads live / stalled / polling / reconnecting / offline and its tooltip shows
   "data as of HH:MM:SS" (SPEC-0647).
   Every server value is rendered with textContent only. createApp(env) takes every browser
   object it touches, so the logic runs under node with a fake DOM (tests/js). */

var POLL_MS = 15000;
var LOADING_MS = 2000;              /* SPEC-0663: the retry while the server is still loading */
var TICK_MS = 1000;
var STALE_S = 60;                   /* SPEC-0434: the stale banner after this long unconfirmed */
var STALL_MS = 30000;               /* SPEC-0434: an open stream silent this long reads "stalled" */
var READ_MS = 10000;                /* SPEC-0434: request timeouts */
var ROAD_READ_MS = 30000;           /* SPEC-0635: a roadmap build can take more than READ_MS */
var DRILL_MS = 10000;                /* SPEC-0617: an open drilldown reloads this long after a load */
var DRILL_FINAL = ["MERGED", "ABANDONED"];  /* HANDED_OFF still moves: the sweep merges it */
var DRILL_REFUSED = [401, 403, 404];        /* not retried: no repeated refusals in the audit log */
var WRITE_MS = 20000;
var VISIT_MS = 60000;                 /* SPEC-0975: at most one visit a minute */
var AGG_MS = 60000;                 /* SPEC-0614: a cold read goes through every ledger */
var GONE_MS = 60000;                /* SPEC-0434: an answered escalation stays hidden at most this long */
var OLD_TOKEN_KEY = "nw-dashboard-token";   /* SPEC-0428: removed from storage when found */
var TAIL_MAX_LINES = 1000;
var WATCHDOG_MS = 45000;            /* SPEC-0402: a stream silent this long (3 heartbeats) is dropped */
var BACKOFF_MIN_MS = 2000;
var BACKOFF_MAX_MS = 30000;

var MSG_401 = "The dashboard refused this request (401).";
var MSG_403 = "This device is not allowed to view the dashboard.";
var MSG_ERR = "Can't reach the dashboard.";

/* SPEC-0402: an incremental Server-Sent Events parser. push(text) takes chunks split anywhere
   (inside a line, between a CR and its LF); events, comments and `retry:` go to the callbacks. */
function createSseParser(on) {
  var buf = "", data = [], type = "", id = null;

  function dispatch() {
    if (data.length) on.event({ type: type || "message", id: id, data: data.join("\n") });
    data = []; type = "";
  }

  function line(l) {
    if (l === "") return dispatch();
    if (l.charAt(0) === ":") { if (on.comment) on.comment(l.slice(1).replace(/^ /, "")); return; }
    var i = l.indexOf(":");
    var field = i < 0 ? l : l.slice(0, i);
    var val = i < 0 ? "" : l.slice(i + 1).replace(/^ /, "");
    if (field === "data") data.push(val);
    else if (field === "event") type = val;
    else if (field === "id") id = val;
    else if (field === "retry" && /^[0-9]+$/.test(val) && on.retry) on.retry(Number(val));
  }

  function push(text) {
    buf += text;
    var m;
    while ((m = /\r\n|\n|\r/.exec(buf)) !== null) {
      if (m[0] === "\r" && m.index + 1 === buf.length) break;   /* maybe half of a CRLF */
      var l = buf.slice(0, m.index);
      buf = buf.slice(m.index + m[0].length);
      line(l);
    }
  }

  return { push: push };
}

function isErr(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v) &&
    Object.keys(v).length === 1 && typeof v.error === "string";
}

function num(v) {
  var n = Number(v);
  return typeof v === "number" || (typeof v === "string" && v !== "") ? (isFinite(n) ? n : null) : null;
}

function formatUsd(v) {
  var n = num(v);
  return "$" + (n === null ? 0 : n).toFixed(2);
}

function formatAge(s) {
  var n = num(s);
  if (n === null) return "?";
  n = Math.max(0, Math.floor(n));
  if (n < 60) return n + "s";
  if (n < 3600) return Math.floor(n / 60) + "m";
  if (n < 86400) return Math.floor(n / 3600) + "h " + Math.floor((n % 3600) / 60) + "m";
  return Math.floor(n / 86400) + "d " + Math.floor((n % 86400) / 3600) + "h";
}

/* Age now = the age at generated_at plus the server time elapsed since; never negative. */
function displayAge(ageS, generatedMs, serverNowMs) {
  var base = num(ageS);
  if (base === null) return null;
  var delta = isFinite(generatedMs) && isFinite(serverNowMs) ? Math.max(0, serverNowMs - generatedMs) / 1000 : 0;
  return Math.floor(base + delta);
}

function needCount(snap) {
  var inbox = snap.inbox || {};
  var n = 0;
  if (Array.isArray(inbox.escalations)) n += inbox.escalations.length;
  if (Array.isArray(inbox.parks)) n += inbox.parks.length;
  return n;
}

/* SPEC-0861: home.js words the code notices for the header and the home page alike */
function noticeLib() { return typeof window !== "undefined" && window.nwHome ? window.nwHome : require("./home.js"); }

function errorSections(snap) {
  var h = snap.health || {};
  var inbox = snap.inbox || {};
  var cands = [["stewards", h.stewards]];
  if (noticeLib().develops(snap)) cands.push(["herdr watch", h.herdr_watch]);
  ["totals", "slots", "gate_pools", "gate_slots", "spec_reviews", "main", "active", "needs_you", "conductor_handling", "waiting",
    "backlog", "delivered", "recent_events", "tuning"].forEach(function (k) { cands.push([k, snap[k]]); });
  cands.push(["inbox.escalations", inbox.escalations], ["inbox.parks", inbox.parks]);
  return cands.filter(function (c) { return isErr(c[1]); }).map(function (c) { return c[0]; });
}

/* ---- an in-flight row in words (SPEC-0640) ---- */

/* SPEC-0625: a long park text's first words; the whole text when it is short */
function parkHeadline(detail) {
  if (detail.length <= 200) return detail;
  var i = detail.indexOf(": ");
  return i > 0 && i <= 200 ? detail.slice(0, i) : detail.slice(0, 200) + "\u2026";
}

/* ---- a parked campaign (SPEC-0629) ---- */

var BLOCKING = ["blocker", "critical", "must_fix", "major"];

/* why it stopped, in a sentence; an unlisted reason is named, with the park's own first words */
function parkCause(park, h) {
  var last = h.rounds.length ? h.rounds[h.rounds.length - 1] : null;
  var short = parkHeadline(String(park.detail || ""));
  if (park.reason === "loop_exhausted") {
    var used = h.loop_max ? "all " + h.loop_max + " fix loops are used" : "its fix loops are used up";
    return "Stopped because " + used + (last && num(last.score) !== null && num(last.pass_score) !== null && last.score < last.pass_score ?
      " and the last review scored " + last.score + ", below the " + last.pass_score + " it needs." : ".");
  }
  if (park.reason === "cost_cap") return "Stopped at its cost cap. " + short;
  if (park.reason === "human") return "Parked by hand. " + short;
  return "Stopped: " + String(park.reason || "no reason recorded").replace(/_/g, " ") + ". " + short;
}

function blockingOf(r) { return (num(r.major) || 0) + (num(r.must_fix) || 0); }

/* what the score history says about another try */
function roundsCaption(rounds) {
  var first = rounds[0], last = rounds[rounds.length - 1];
  var out = "Pass is " + last.pass_score + ".";
  if (rounds.length > 1) {
    var a = blockingOf(first), b = blockingOf(last);
    out += " Blocking findings " + (a === b ? "stayed at " + a : "went from " + a + " to " + b) +
      " over " + rounds.length + " reviews, shown under each score.";
  }
  return out;
}

/* the last review's findings (by the server's `keys`, blocking first) and all the others, newest
   loop first */
function splitFindings(found, keys) {
  var rank = function (f) { var i = BLOCKING.indexOf(f.severity); return i >= 0 ? i : BLOCKING.length + (f.severity === "nit" ? 1 : 0); };
  var newest = function (f) { return Math.max.apply(null, (f.loops || []).concat(0)); };
  var sorted = found.slice().sort(function (a, b) { return newest(b) - newest(a) || rank(a) - rank(b); });
  return { last: sorted.filter(function (f) { return keys.indexOf(f.key) >= 0; }),
           earlier: sorted.filter(function (f) { return keys.indexOf(f.key) < 0; }) };
}

/* the error a review round in which every reviewer failed ended with; null for any other line */
function failedRound(line) {
  if (line.kind !== "review_round" || !/^Review round[^:]*: (\u2717 [^\u2717\u2713\u2192\u00b7]+ error\s*)+(\u00b7|$)/.test(line.text)) return null;
  var why = (line.children || []).map(function (c) { return /: error \u2014 (.+)$/.exec(c.text || ""); }).filter(Boolean)[0];
  return why ? why[1].split(". ")[0] : "no error recorded";
}

/* two or more such rounds in a row become one line holding them */
function foldFailed(lines) {
  var out = [], run = [];
  function flush() {
    if (run.length < 2) out = out.concat(run);
    else out.push({ id: "f" + run[0].id, text: run.length + " review rounds in a row failed: " + failedRound(run[0]),
                    tone: "bad", quiet: false, folded: run });
    run = [];
  }
  lines.forEach(function (l) {
    if (failedRound(l) !== null) { run.push(l); return; }
    flush();
    out.push(l);
  });
  flush();
  return out;
}

/* conn: "ok" | "stale" | "error" | "denied" | "none" (nothing received yet) |
   "loading" (SPEC-0663: the server is still building its first document) */
function assess(snap, conn) {
  if (conn === "loading") return { level: "grey", reason: "loading" };
  if (!snap) {
    return { level: "grey", reason: conn === "denied" ? "no access" : conn === "error" ? "offline" : "loading" };
  }
  if (conn === "stale") return { level: "grey", reason: "stale" };
  if (conn === "error") return { level: "grey", reason: "offline" };
  if (conn === "denied") return { level: "grey", reason: "no access" };
  var h = snap.health || {};
  var runner = h.runner;
  var cond = h.conductor;
  /* SPEC-0869: a runner that never ran is not down; the home page's `troubleModel` says so too */
  var notStarted = !!runner && !isErr(runner) && !(runner.lease && runner.lease.held) && runner.ran === false;
  var red = [];
  if (isErr(runner)) red.push("runner error");
  else if (!notStarted && (!runner || !runner.lease || !runner.lease.held)) red.push("runner down");
  var lib = noticeLib(), updating = lib.nwUpdating(snap), absent = lib.absenceWords(cond);
  if (isErr(cond)) red.push("conductor error");
  else if (absent) red.push(absent);                                          /* SPEC-0874 */
  else if (cond && !cond.pid && num(cond.cursor_age_s) !== null) red.push(lib.WORDS.conductor);  /* SPEC-0661 */
  function said(level, words) {
    return { level: level,
             reason: (notStarted ? ["runner not started yet"] : []).concat(words, updating ? lib.UPDATING : []).join(", ") };
  }
  var settings = lib.configWords(snap);                        /* SPEC-0871 */
  var temp = lib.tempWords(snap);                              /* SPEC-0887 */
  var pending = lib.pendingUpdate(snap);                       /* SPEC-0971 */
  var update = pending ? [lib.UPDATE_PENDING] : [];
  if (red.length) return said("red", red.concat(temp, update, settings));
  var amber = temp.slice();
  if (runner.lease && runner.lease.stale) amber.push(lib.WORDS.stale);
  if (runner.draining && runner.draining.reason !== "code_changed") amber.push(lib.WORDS.stopping);
  amber = amber.concat(update);
  /* SPEC-0618: a park shows whoever owns it; needs_you only when the inbox counts nothing */
  var need = needCount(snap) || (Array.isArray(snap.needs_you) ? snap.needs_you.length : 0);
  if (need) amber.push(need + " need you");
  var parked = Array.isArray(snap.conductor_handling) ? snap.conductor_handling.length : 0;
  if (parked) amber.push(parked + " parked");
  var errs = errorSections(snap);
  if (errs.length) amber.push(errs.length + " section" + (errs.length === 1 ? "" : "s") + " in error");
  amber = amber.concat(settings);
  var quiet = pending && !pending.late ? 1 : 0;       /* SPEC-0971: said, but not a warning */
  if (amber.length > quiet) return said("amber", amber);
  if (notStarted || quiet) return said("grey", amber);
  return { level: "green", reason: updating ? lib.UPDATING : "all good" };
}

function healthLevel(snap, conn) {
  return assess(snap, conn).level;
}

function labelOf(r) { return (r && (r.label || r.spec_id || r.campaign)) || "-"; }

function createApp(env) {
  var doc = env.document;
  /* SPEC-0610: the graph renderer (flow.js) */
  var flowLib = env.flow || (typeof window !== "undefined" ? window.nwFlow : require("./flow.js"));
  /* SPEC-0648: the campaign page's model and drawing (runpage.js) */
  var runLib = env.run || (typeof window !== "undefined" ? window.nwRun : require("./runpage.js"));
  var panelsLib = env.panels || (typeof window !== "undefined" ? window.nwPanels : require("./runpanels.js"));
  var itemsLib = env.items || (typeof window !== "undefined" ? window.nwItems : require("./runitems.js"));
  /* SPEC-0638: the roadmap's lane layout (lanes.js) */
  var lanesLib = env.lanes || (typeof window !== "undefined" ? window.nwLanes : require("./lanes.js"));
  var homeLib = env.home || (typeof window !== "undefined" ? window.nwHome : require("./home.js"));
  var namesLib = env.names || (typeof window !== "undefined" ? window.nwNames : require("./worknames.js"));
  /* SPEC-0903: the System page */
  var systemLib = env.system || (typeof window !== "undefined" ? window.nwSystem : require("./system.js"));
  /* SPEC-0780: the ideas page */
  var ideasLib = env.ideas || (typeof window !== "undefined" ? window.nwIdeas : require("./ideas.js"));
  /* SPEC-0973: the story page; the dashboard works without it */
  var storyLib = env.story || (typeof window !== "undefined" ? window.nwStory : require("./story.js"));
  if (env.onResize) env.onResize(function () { onRoadResize(); if (dv.cid && dv.doc) { hideTip(); renderRun(); renderChart(); renderPane(); } });
  doc.addEventListener("keydown", function (ev) { if (ev && ev.key === "Escape") { unhover(); if (!escapeCard()) closePanel(); } });
  var st = {
    snap: null, rev: null, conn: "none", code: null, generatedMs: NaN,
    anchor: null, lastOk: null, startedAt: null, visibleSince: null,
    inflight: null, pollTimer: null, tickTimer: null, ages: [], shown: {}, csrf: null
  };
  /* SPEC-0402 stream state. mode: off (hidden or not started), polling (waiting to retry),
     reconnecting (a retry in flight), live. gen invalidates a superseded stream. */
  var lv = { mode: "off", gen: 0, ctrl: null, backoff: BACKOFF_MIN_MS, retryTimer: null,
             dogTimer: null, failed: false, openedAt: null };

  var home = homeLib.createHome({
    doc: doc, env: env,
    serverNow: function () { return serverNow(); },
    forms: function (e, auto) { return escNode(e, auto, !auto); },
    flash: function () { return flash; },
    navigate: function (hash) { env.location.hash = hash; route(); chrome(); },
    retry: function () { onOnline(); },
    suggest: function (id, form) { return answerSuggestion(id, form); },
    reorder: function (body) { return reorderQueue(body); },
    tune: function (id, form) { return tuneSetting(id, form); },
    suggestWork: function (key, step, form, token) { return workAction(key, step, form, token); },
    addControl: function (entry, onApplied, onBusy) { return workControl(entry, onApplied, onBusy); },
    covered: function () { return onStory; },
    refetch: function () { refetch(); }
  });

  var onStory = false;
  var story = storyLib ? storyLib.createStory({
    doc: doc, env: env,
    read: function () {
      return bounded("/api/story", { cache: "no-store", credentials: "same-origin" }, READ_MS, readJson);
    },
    write: function (project, period) {
      return storyPost("/api/story/write", { project: project, period: period });
    },
    hide: function () { return storyPost("/api/story/hide", {}); },
    moved: function () { home.redraw(); },
    view: function () { return home.view(); },
    answer: function (key, button) { home.open(key, true, false, button); },
    navigate: function (hash) { env.location.hash = hash; route(); chrome(); }
  }) : null;

  var ideas = ideasLib.createIdeas({
    doc: doc, env: env,
    queueControl: function (id, onApplied) { return ideaQueueControl(id, onApplied); },
    careControl: function (id, onApplied) { return ideaCareControl(id, onApplied); },   /* SPEC-0894 */
    firstStep: function () { return st.snap && st.snap.first_step; },           /* SPEC-0869 */
    request: function (path, headers) {
      return bounded(path, { cache: "no-store", credentials: "same-origin", headers: headers }, READ_MS, readJson);
    }
  });

  var system = systemLib.createSystem({
    doc: doc, env: env,
    request: function (path, headers) {
      return bounded(path, { cache: "no-store", credentials: "same-origin", headers: headers }, READ_MS, readJson);
    }
  });

  function hidden() { return env.visibility() === "hidden"; }
  function $(id) { return doc.getElementById(id); }

  function el(tag, cls, text) {
    var e = doc.createElement(tag);
    if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }

  function put(id, nodes) {
    var host = $(id);
    host.replaceChildren.apply(host, nodes);
  }

  /* SPEC-0706: the roadmap's card goes where the page says, through CSSOM */
  function placeAt(node, left, top) {
    node.style.left = left + "px";
    node.style.top = top + "px";
  }

  function setText(id, text) {
    if (st.shown[id] === text) return;
    st.shown[id] = text;
    $(id).textContent = text;
  }

  function serverNow() {
    var t = env.now();
    return st.anchor ? st.anchor.server + (t - st.anchor.local) : t;
  }

  /* SPEC-0434: `env.fetch(path, opts)` and then `read(res)`, together bounded by `ms`. Resolves
     `{res, val}`; rejects on a network error, or with `err.timeout` once `ms` passed (the
     request is aborted when env.abort exists). A hung request can never wedge the page. */
  function bounded(path, opts, ms, read) {
    var ctrl = env.abort ? env.abort() : null;
    var o = {};
    Object.keys(opts || {}).forEach(function (k) { o[k] = opts[k]; });
    if (ctrl) o.signal = ctrl.signal;
    var timer = null;
    var work = (async function () {
      var res = await env.fetch(path, o);
      var val = read ? await read(res) : null;
      return { res: res, val: val };
    })();
    work.catch(function () { /* settled after the timeout: nobody waits for it */ });
    var limit = new Promise(function (resolve, reject) {
      timer = env.setTimeout(function () {
        timer = null;
        if (ctrl) { try { ctrl.abort(); } catch (e) { /* closed */ } }
        var err = new Error("timeout");
        err.timeout = true;
        reject(err);
      }, ms);
    });
    return Promise.race([work, limit]).finally(function () {
      if (timer !== null) { env.clearTimeout(timer); timer = null; }
    });
  }

  function readJson(res) {
    return Promise.resolve().then(function () { return res.json(); }).catch(function () { return null; });
  }

  function clockS(ms) {
    var d = new Date(ms);
    if (isNaN(d.getTime())) return "--:--:--";
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  /* the server-clock time of the last confirmation (a 200 / 304 or any stream byte); for a
     document marked as old, of its build: confirming it says nothing about the data (SPEC-0716) */
  function asOfMs() {
    if (marked()) return Date.parse(st.snap.generated_at);
    if (st.lastOk === null) return NaN;
    return st.anchor ? st.anchor.server + (st.lastOk - st.anchor.local) : st.lastOk;
  }

  /* ---- ages ---- */

  /* A node whose text is prefix + the live age of `base` (an *_age_s style field). */
  function ageNode(tag, cls, prefix, base) {
    var n = el(tag, cls);
    if (num(base) === null) {
      n.textContent = prefix + "?";
      return n;
    }
    var fn = function () { return prefix + formatAge(displayAge(base, st.generatedMs, serverNow())); };
    n.textContent = fn();
    st.ages.push({ node: n, fn: fn });
    return n;
  }

  function updateAges() {
    home.tick();
    st.ages.forEach(function (a) {
      var t = a.fn();
      if (a.node.textContent !== t) a.node.textContent = t;
    });
  }

  /* ---- rendering ---- */

  function muted(name, v) { return el("p", "muted", name + ": " + v.error); }

  function row(key, value) {
    var r = el("div", "row");
    r.appendChild(el("span", "k", key));
    r.appendChild(el("span", "v", value));
    return r;
  }

  /* ---- the decisions inbox (SPEC-0403 payload, SPEC-0429 answers) ---- */

  /* Per-escalation UI state survives re-renders: typed text, ticked boxes, an open confirm
     panel. A redraw keeps the focus and the scroll position (home.js). */
  var ui = {};
  var flash = [];
  var gone = {};          /* SPEC-0434: answered id -> hide-until (ms), until a snapshot lacks it */

  function isGone(id) { return gone[id] !== undefined && gone[id] > env.now(); }

  /* drop hidden ids the snapshot no longer lists (it caught up) or whose time ran out */
  function pruneGone(snap) {
    var inbox = (snap && snap.inbox) || {};
    var listed = {};
    [inbox.escalations, inbox.auto_applied].forEach(function (l) {
      if (Array.isArray(l)) l.forEach(function (e) { if (e && e.id) listed[e.id] = true; });
    });
    Object.keys(gone).forEach(function (id) {
      if (!listed[id] || gone[id] <= env.now()) delete gone[id];
    });
  }

  function uiOf(id) {
    if (!ui[id]) ui[id] = { text: "", note: "", reason: "", waive: {}, attest: {}, confirm: null, msg: null, busy: false, replanned: false };
    return ui[id];
  }

  /* A campaign link (SPEC-0430): a button that sets the #/c/<cid> route (no href attribute is
     ever written from data, SPEC-0413's guard). */
  /* SPEC-0692: the short name a merge or a repair keeps as its name */
  function presentName(identity, label, specId, cid) {
    return homeLib.shortId({ label: label, kind: identity.kind, spec_id: specId, campaign: cid });
  }
  /* the tag and name of one item, from a row's `identity` and its document's `project_slots` */
  function named(identity, slots, fallback, tag, linked) {
    return [namesLib.tagNode(doc, identity.project, slots), namesLib.nameNode(doc, identity, fallback, tag, linked)];
  }

  function link(text, cid) {
    return button(text, "camp", function () {
      env.location.hash = "#/c/" + encodeURIComponent(cid);
      route();
    });
  }

  function button(text, cls, fn) {
    var b = el("button", cls, text);
    b.setAttribute("type", "button");
    b.addEventListener("click", function (ev) { if (ev && ev.preventDefault) ev.preventDefault(); fn(); });
    return b;
  }

  function field(tag, label, value, onInput) {
    var wrap = el("label", "field");
    wrap.appendChild(el("span", "k", label));
    var f = el(tag, "");
    f.value = value;
    f.addEventListener("input", function () { onInput(f.value); });
    f.nwKey = "field:" + label;
    wrap.appendChild(f);
    return wrap;
  }

  function check(label, on, onChange) {
    var wrap = el("label", "check");
    var c = el("input", "");
    c.setAttribute("type", "checkbox");
    c.checked = !!on;
    c.addEventListener("change", function () { onChange(!!c.checked); });
    c.nwKey = "check:" + label;
    wrap.appendChild(c);
    wrap.appendChild(el("span", "", label));
    return wrap;
  }

  function rerenderInbox() {
    if (st.snap) updateHome();
  }

  function writeHeaders() {
    var h = { "Content-Type": "application/json" };
    var c = st.csrf || (env.csrf ? env.csrf() : null);
    if (c) h["X-NW-CSRF"] = c;
    return h;
  }

  async function post(path, body, ms) {
    var r;
    ms = ms || WRITE_MS;
    try {
      r = await bounded(path, { method: "POST", cache: "no-store", credentials: "same-origin",
                                headers: writeHeaders(), body: JSON.stringify(body) }, ms, readJson);
    } catch (e) {
      return { status: 0, timeout: !!(e && e.timeout),
               body: { error: e && e.timeout ? "No reply from the dashboard within " + (ms / 1000) + " s." : MSG_ERR } };
    }
    var out = r.val;
    return { status: r.res.status, body: out && typeof out === "object" && !Array.isArray(out) ? out : {} };
  }

  function badCsrf(r) { return r.status === 403 && r.body && r.body.reason === "bad_csrf"; }

  async function storyPost(path, body) {
    var r = await post(path, body);
    if (badCsrf(r) && await refreshCsrf()) r = await post(path, body);
    return r;
  }

  /* SPEC-0975: a visit says a person has the page in front of them; one a minute at most. The
     story data is read only after it. */
  var visited = null;
  function visit() {
    if (!env.webdriver || hidden() || env.webdriver()) return;
    var now = env.now();
    if (visited !== null && now - visited < VISIT_MS) return;
    visited = now;
    var sent = storyPost("/api/story/visit", {});
    if (story) story.visit(sent);
  }
  function onInput(ev) { if (ev && ev.isTrusted === true) visit(); }
  function badToken(r) { return r.status === 400 && r.body && r.body.reason === "bad_plan_token"; }

  /* SPEC-0434: a fresh CSRF value from the page itself (same-origin GET /), for a secret that
     changed under an open page. True when one was read. */
  async function refreshCsrf() {
    try {
      var r = await bounded("/", { cache: "no-store", credentials: "same-origin" }, READ_MS, function (res) {
        return res.status === 200 && res.text ? res.text() : null;
      });
      var m = typeof r.val === "string" ? /<meta name="nw-csrf" content="([A-Za-z0-9_.-]+)">/.exec(r.val) : null;
      if (m) { st.csrf = m[1]; return true; }
    } catch (e) { /* unreachable: the refusal stays on screen */ }
    return false;
  }

  function refusalText(r) {
    var b = r.body || {};
    if (r.status === 409) {
      var who = b.by ? " by " + b.by : "";
      var when = b.at ? " at " + b.at : "";
      if (b.status === "answered" || b.status === "withdrawn") return "Already " + b.status + who + when + ". " + (b.error || "");
      return "No longer applicable: " + (b.error || b.status || "conflict");
    }
    if (r.status === 403 && b.reason === "bad_csrf") return "The dashboard refused this page's credentials (bad_csrf): reload the page, then answer again.";
    if (r.status === 403) return "This device may not answer (" + (b.reason || "forbidden") + ").";
    if (r.status === 0) return b.error || MSG_ERR;
    return (b.error || (r.status >= 500 ? "The dashboard failed" : "Refused")) + " (" + r.status + ")";
  }

  /* SPEC-0799: one click on a suggestion: the plan, then the apply with its token. After a
     `bad_csrf` both are posted once more, for the token is signed with the same secret */
  async function answerSuggestion(id, form) {
    var path = "/api/order/" + encodeURIComponent(id);
    async function both() {
      var r = await post(path + "/plan", { form: form });
      if (r.status !== 200) return r;
      return post(path + "/apply", { form: form, plan_token: r.body.plan_token });
    }
    var r = await both();
    if (badCsrf(r) && await refreshCsrf()) r = await both();
    return r.status === 200 ? { ok: true } : { ok: false, error: r.body.error || refusalText(r) };
  }

  /* SPEC-0802: a move or an undo in the queue, with no confirm step: the plan, then the apply
     with its token; after a `bad_csrf` both once more */
  async function reorderQueue(body) {
    async function both() {
      var r = await post("/api/queue-order/plan", body);
      if (r.status !== 200) return r;
      return post("/api/queue-order/apply", Object.assign({ plan_token: r.body.plan_token }, body));
    }
    var r = await both();
    if (badCsrf(r) && await refreshCsrf()) r = await both();
    return r.status === 200 ? { ok: true } : { ok: false, error: r.body.error || refusalText(r) };
  }

  /* SPEC-0974: apply, dismiss or undo setting advice: the plan, then the apply with its token */
  async function tuneSetting(id, form) {
    var path = "/api/tuning/" + encodeURIComponent(id);
    async function both() {
      var r = await post(path + "/plan", { form: form });
      if (r.status !== 200) return r;
      return post(path + "/apply", { form: form, plan_token: r.body.plan_token });
    }
    var r = await both();
    if (badCsrf(r) && await refreshCsrf()) r = await both();
    return r.status === 200 ? { ok: true } : { ok: false, error: r.body.error || refusalText(r) };
  }

  /* `notice` (SPEC-0434): shown with the new confirm panel when the page re-plans by itself */
  async function planAnswer(e, body, notice) {
    var u = uiOf(e.id);
    if (u.busy) return;
    if (!notice) u.replanned = false;          /* the human's own plan: a fresh retry budget */
    if (u.note.trim()) body.note = u.note;
    u.busy = true; u.msg = null;
    rerenderInbox();
    var path = "/api/escalations/" + encodeURIComponent(e.id) + "/plan";
    var r = await post(path, body);
    if (badCsrf(r) && await refreshCsrf()) r = await post(path, body);   /* a plan writes nothing: retry once */
    u.busy = false;
    if (r.status === 200 && r.body.plan_token) {
      u.confirm = { body: body, res: r.body };
      if (notice) u.msg = { cls: "warn", text: notice };
    } else {
      u.confirm = null;
      u.msg = { cls: "err", text: refusalText(r) };
      if (r.status === 409) refetch();
    }
    rerenderInbox();
  }

  /* a plan's answer without its token and note, to compare two plans */
  function planFacts(res) {
    return JSON.stringify(res, function (k, v) { return k === "plan_token" || k === "note" ? undefined : v; });
  }

  async function confirmAnswer(e) {
    var u = uiOf(e.id);
    if (u.busy || !u.confirm) return;
    /* SPEC-0661: a note changed after planning is planned again; it is answered at once only
       when the new plan differs in nothing else */
    if ((u.confirm.body.note || "") !== (u.note.trim() ? u.note : "")) {
      var before = u.confirm.res;
      var again = Object.assign({}, u.confirm.body);
      delete again.note;
      await planAnswer(e, again);
      if (u.confirm && u.confirm.res !== before && planFacts(u.confirm.res) === planFacts(before)) return confirmAnswer(e);
      return;
    }
    var planned = {};
    Object.keys(u.confirm.body).forEach(function (k) { planned[k] = u.confirm.body[k]; });
    var body = {};
    Object.keys(planned).forEach(function (k) { body[k] = planned[k]; });
    body.plan_token = u.confirm.res.plan_token;
    u.busy = true; u.msg = null;
    rerenderInbox();
    var r = await post("/api/escalations/" + encodeURIComponent(e.id) + "/answer", body);
    u.busy = false;
    if (r.status === 200) {
      gone[e.id] = env.now() + GONE_MS;        /* SPEC-0434: out of the inbox now, not at the next rev */
      flash.unshift({ id: e.id, auto: !!e.auto_answer, cls: "ok", text: clockS(env.now()) + " " + e.id + " answered: " + (r.body.summary || "") +
        (r.body.event_error ? " (the conductor was NOT woken: " + r.body.event_error + ")" : " — the conductor applies it.") });
      flash = flash.slice(0, 3);
      delete ui[e.id];
      rerenderInbox();
      refetch();
      return;
    }
    u.confirm = null;
    var expired = r.status === 409 && r.body.status === "plan_expired";
    if ((badCsrf(r) || badToken(r) || expired) && !u.replanned) {
      /* SPEC-0434: the server's secret changed under this page (a restart before SPEC-0434, or a
         rotated secret), or the confirm panel sat open too long. Never re-send an answer blind:
         re-plan, and the human confirms again. */
      u.replanned = true;
      if (badCsrf(r)) await refreshCsrf();
      return planAnswer(e, planned, expired ? "The confirmation expired: check it and confirm again." :
        "The dashboard restarted since this was planned: check it and confirm again.");
    }
    if (r.status === 0) {
      u.msg = { cls: "err", text: r.body.error + " The answer may or may not have been applied: the inbox shows which once the dashboard answers." };
      refetch();
    } else {
      u.msg = { cls: "err", text: refusalText(r) };
      if (r.status === 409) refetch();
    }
    rerenderInbox();
  }

  function confirmNode(e, u) {
    var res = u.confirm.res;
    var plan = res.plan || {};
    var box = el("div", "confirm");
    box.appendChild(el("p", "k", "Confirm this answer"));
    box.appendChild(el("p", "summary", plan.summary || ""));
    if (plan.reverses_summary) box.appendChild(el("p", "muted", "reverses the auto answer: " + plan.reverses_summary));
    var ov = plan.override;
    if (ov) {
      (ov.waive || []).forEach(function (w) { box.appendChild(el("p", "muted", "waive " + w.id + " · " + (w.severity || "") + " " + (w.title || ""))); });
      (ov.attest || []).forEach(function (a) { box.appendChild(el("p", "muted", "attest: " + a)); });
      (ov.implicitly_attested || []).forEach(function (a) { box.appendChild(el("p", "muted", "implicitly attested: " + a)); });
    }
    box.appendChild(el("p", "effect", res.effect || ""));
    box.appendChild(field("textarea", "Note for the queue (optional)", u.note, function (v) { u.note = v; }));
    var row2 = el("div", "actions");
    row2.appendChild(button(u.busy ? "Answering…" : "Confirm", "primary", function () { confirmAnswer(e); }));
    row2.appendChild(button("Back", "", function () { u.confirm = null; rerenderInbox(); }));
    box.appendChild(row2);
    return box;
  }

  /* `bare`: the preview already shows the id and the one-line question */
  function escNode(e, auto, bare) {
    var u = uiOf(e.id);
    var d = el("div", "need esc");
    d.setAttribute("data-esc", String(e.id));
    if (!bare) {
      var head = el("div", "head");
      head.appendChild(el("span", "id", e.id));
      var who = null;
      if (e.identity) {
        var parts = named(e.identity, (st.snap || {}).project_slots,
                          presentName(e.identity, e.label, e.spec_id, e.campaign), "span");
        head.appendChild(parts[0]);
        who = parts[1];
      }
      var at = e.campaign ? link(who ? "" : labelOf(e), e.campaign) : el("span", "who", who ? null : labelOf(e));
      if (who) at.appendChild(who);
      head.appendChild(at);
      d.appendChild(head);
    }
    if (auto) d.appendChild(el("p", "auto", "auto-applied: " + (e.auto_answer || "") + " — you may reverse it once"));
    if (!bare || (e.question_text && e.question_text !== e.question)) {
      d.appendChild(el("p", "question", e.question_text || e.question || ""));
    }
    if (e.error) { d.appendChild(el("p", "muted", e.error)); return d; }
    (Array.isArray(e.facts) ? e.facts : []).forEach(function (f) { d.appendChild(el("p", "fact muted", "· " + f)); });
    if (Array.isArray(e.pictures) && e.pictures.length) {   /* SPEC-1002: the question's own pictures */
      d.appendChild(panelsLib.strip(doc, { key: e.id, files: e.pictures }));
    }
    if (e.recommendation !== null && e.recommendation !== undefined) {
      var rec = (e.options || []).filter(function (o) { return String(o.n) === String(e.recommendation); })[0];
      d.appendChild(el("p", "muted", "recommended: " + e.recommendation + (rec ? " (" + rec.label + ")" : "")));
    }
    if (u.msg) d.appendChild(el("p", "msg " + u.msg.cls, u.msg.text));
    if (u.busy && !u.confirm) d.appendChild(el("p", "muted busy", "working…"));
    if (!e.answerable) {
      d.appendChild(el("p", "muted", e.pending ? "Waiting for the campaign to park; answer once it does." : "Not answerable: " + (e.why_not || "?")));
      return d;
    }
    if (u.confirm) { d.appendChild(confirmNode(e, u)); return d; }
    var forms = Array.isArray(e.forms) ? e.forms : [];
    if (forms.indexOf("choose") >= 0) {
      var opts = el("div", "options");
      (e.options || []).forEach(function (o) {
        var label = o.n + ". " + o.label + (String(o.n) === String(e.recommendation) ? " (recommended)" : "");
        var rec = String(o.n) === String(e.recommendation);
        opts.appendChild(button(label, rec ? "opt rec" : "opt", function () { planAnswer(e, { form: "choose", choose: o.n }); }));
      });
      d.appendChild(opts);
    }
    if (forms.indexOf("text") >= 0) {
      d.appendChild(field("textarea", "or answer in your words", u.text, function (v) { u.text = v; }));
      d.appendChild(button("Answer with this text", "", function () {
        if (!u.text.trim()) { u.msg = { cls: "err", text: "Write an answer first." }; rerenderInbox(); return; }
        planAnswer(e, { form: "text", text: u.text });
      }));
    }
    if (forms.indexOf("override") >= 0) {
      var ov = el("details", "override");
      ov.appendChild(el("summary", "", "Override the review (waive findings / attest ACs)"));
      (e.findings || []).forEach(function (f) {
        ov.appendChild(check("waive " + f.id + " · " + (f.severity || "") + " " + (f.title || ""), u.waive[f.id], function (on) { u.waive[f.id] = on; }));
      });
      (e.unmet_acs || []).forEach(function (a) {
        ov.appendChild(check("attest met: " + a, u.attest[a], function (on) { u.attest[a] = on; }));
      });
      ov.appendChild(field("textarea", "reason (required)", u.reason, function (v) { u.reason = v; }));
      ov.appendChild(button("Plan this override", "", function () {
        var w = Object.keys(u.waive).filter(function (k) { return u.waive[k]; });
        var a = Object.keys(u.attest).filter(function (k) { return u.attest[k]; });
        planAnswer(e, { form: "override", waive: w, attest: a, reason: u.reason });
      }));
      if (Object.keys(u.waive).some(function (k) { return u.waive[k]; }) ||
          Object.keys(u.attest).some(function (k) { return u.attest[k]; }) || u.reason) ov.setAttribute("open", "");
      d.appendChild(ov);
    }
    d.appendChild(field("input", "note (optional, kept with the answer)", u.note, function (v) { u.note = v; }));
    return d;
  }

  /* SPEC-0624: the drilldown header's cost against the cap: the fill, its fix-loop end hatched,
     a tick at the project's typical campaign cost, and the same in words */
  function costBar(state, flow, medians) {
    var cost = num(state.cost_usd) || 0, cap = num(state.cap_usd);
    var box = el("div", "cost");
    if (cap === null || cap <= 0) {
      box.appendChild(el("p", "", formatUsd(cost) + " · no cap"));
      cap = null;
    }
    var near = cap !== null && cost / cap >= 0.8;
    var loop = Math.min((flow && !isErr(flow) && num(flow.loop_cost_usd)) || 0, cost);
    var known = medians && !isErr(medians);
    var typical = known ? medians.cost : null;
    var median = typical ? num(typical.median_usd) : null;
    if (cap !== null) {
      box.appendChild(el("p", "", (near ? "▲ " : "") + formatUsd(cost) + " of " + formatUsd(cap) +
                         " cap · " + Math.round(cost / cap * 100) + "%"));
      var bar = el("div", "cost-bar" + (near ? " is-near" : ""));
      bar.setAttribute("aria-hidden", "true");
      var whole = Math.min(cost / cap, 1), first = Math.min((cost - loop) / cap, 1);
      var part = function (cls, style, share) {
        var e = el("div", cls);
        e.style[style] = Math.round(share * 1e6) / 1e4 + "%";  /* CSSOM: no style attribute */
        bar.appendChild(e);
      };
      part("cost-first", "width", first);
      if (loop > 0) part("cost-loop", "width", whole - first);
      if (median !== null) part("cost-tick", "left", Math.min(median / cap, 1));
      box.appendChild(bar);
    }
    var words = [];
    if (loop > 0) words.push("fix loops " + formatUsd(loop));
    if (median !== null) {
      words.push("typical campaign " + formatUsd(median) + " (median of " + typical.samples +
                 " delivered in " + medians.window_days + " days)" +
                 (cap !== null && median > cap ? ", above this cap" : ""));
    } else if (known) words.push("typical campaign: not enough data");
    if (words.length) box.appendChild(el("p", "muted", words.join(" · ")));
    return box;
  }

  function clock(ts) {
    var d = new Date(ts);
    if (isNaN(d.getTime())) return "--:--";
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    return p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function render() {
    var snap = st.snap;
    st.ages = [];
    st.generatedMs = Date.parse(snap.generated_at);
    /* Time since the last successful poll (200 or 304), not since generated_at: on a quiet
       queue rev does not change, so generated_at stays old while every poll confirms it. */
    st.ages.push({ node: $("updated"), fn: function () {
      if (st.lastOk === null) return "waiting for data";
      if (updating()) return "data from " + builtAt() + " \u00b7 updating";
      var since = Math.max(0, (env.now() - st.lastOk) / 1000);
      return "data as of " + clockS(asOfMs()) + " · checked " + formatAge(since) + " ago";
    } });
    updateHome();
    updateAges();
  }

  /* ---- the home page (SPEC-0661, home.js) ---- */

  function onHome() { return !dv.cid && !rd.open && ag.filters === null; }

  function lostConn() {
    var cs = st.conn === "none" && isStale() ? "stale" : connState();
    return cs === "stale" || cs === "error" || cs === "denied" ? cs : "none";
  }

  function updateHome() {
    var hidden_ = {};
    Object.keys(gone).filter(isGone).forEach(function (id) { hidden_[id] = true; });
    st.shown.lost = lostConn();
    var since = st.lastOk === null ? st.startedAt : st.lastOk;
    /* SPEC-0716: a marked document's age counts from its build, on the browser's clock */
    if (marked() && st.anchor) since = st.anchor.local + (asOfMs() - st.anchor.server);
    home.update(st.snap, { conn: st.shown.lost === "none" ? "ok" : st.shown.lost, gone: hidden_,
                           sinceMs: since,
                           updating: updating() ? builtAt() : null,
                           held: !!st.snap && st.snap.held === true,
                           asOf: st.lastOk === null ? null : clockS(asOfMs()) });
    if (story) story.update();
    openQuestion();
  }

  /* ---- connection chrome: dot, reason, banner ---- */

  /* SPEC-0673: a held document ages from its last check, also while the server says "loading";
     the grace of becoming visible is only for a page that was never answered */
  function isStale() {
    if (st.conn !== "ok" && st.conn !== "none" && !(st.conn === "loading" && st.snap)) return false;
    var ref = st.lastOk === null ? Math.max(st.startedAt, st.visibleSince || 0) : st.lastOk;
    return env.now() - ref > STALE_S * 1000;
  }

  function connState() {
    return updating() || ((st.conn === "ok" || st.conn === "loading") && isStale()) ? "stale" : st.conn;
  }

  /* A document the server marked as old while it builds a new one: `restored` after a restart
     (SPEC-0705), `held` after a quiet spell (SPEC-0716) */
  function marked() { return !!st.snap && (st.snap.restored === true || st.snap.held === true); }
  function updating() {
    return marked() && (st.conn === "ok" || st.conn === "loading") && !isStale();
  }
  function builtAt() { return clock(st.snap.generated_at); }

  function chrome() {
    var cs = st.conn === "none" && isStale() ? "stale" : connState();
    var a = assess(st.snap, cs);
    if (lostConn() !== (st.shown.lost || "none")) updateHome();
    if (onHome() && cs !== "loading") {      /* SPEC-0661: the home page's own words; SPEC-0663 */
      var view = home.view();
      var t = homeLib.troubleModel(st.snap, cs, view ? view.needs.length : 0);
      a = { level: { ok: "green", w: "amber", r: "red", g: "grey" }[t.dot], reason: t.msg };
    }
    if (updating()) a = { level: a.level, reason: "updating" };
    var dot = $("dot");
    if (st.shown.dot !== a.level) {
      ["green", "amber", "red", "grey"].forEach(function (c) { dot.classList.remove(c); });
      dot.classList.add(a.level);
      st.shown.dot = a.level;
    }
    setText("reason", a.reason);
    /* SPEC-0861: the update sentence wraps on a phone instead of being cut. SPEC-0875: the words
       for what stopped take a second line, and no third: the header keeps its height */
    var update = a.reason.indexOf(homeLib.UPDATING) >= 0;
    var stopped = !update && Object.keys(homeLib.WORDS).some(function (k) { return a.reason.indexOf(homeLib.WORDS[k]) >= 0; });
    $("reason").classList[update ? "add" : "remove"]("whole");
    $("reason").classList[stopped ? "add" : "remove"]("two");
    $("reason").title = a.reason;      /* SPEC-0647: a long reason is ellipsized */
    var msg = "";
    if (updating()) {
      msg = (st.snap.held === true ? "" : "The dashboard restarted. ") +
        "Data from " + builtAt() + ", updating.";
    } else if (cs === "denied") msg = st.code === 403 ? MSG_403 : MSG_401;
    else if (cs === "error") msg = MSG_ERR + (marked() ? " Data from " + builtAt() + "." : "");
    else if (cs === "stale") {
      var since = st.lastOk === null ? st.startedAt : st.lastOk;
      msg = "No update for " + Math.max(0, Math.floor((env.now() - since) / 1000)) + " s" +
        (st.lastOk === null ? "." : ": data as of " + clockS(asOfMs()) + ".");
    }
    if (!msg && typeof window !== "undefined") msg = window.nwPushNote || "";   /* SPEC-0836 */
    setText("banner", msg);
    $("banner").classList.toggle("hidden", msg === "");
    $("main").classList.toggle("greyed", cs !== "ok" && cs !== "none" && !!st.snap);
    indicator();
    updateAges();                            /* the "checked" age moves with the chip, not a tick later */
  }

  /* ---- timers ---- */

  function clearPoll() {
    if (st.pollTimer !== null) { env.clearTimeout(st.pollTimer); st.pollTimer = null; }
  }

  function clearTick() {
    if (st.tickTimer !== null) { env.clearTimeout(st.tickTimer); st.tickTimer = null; }
  }

  function armPoll() {
    clearPoll();
    if (hidden() || lv.mode === "live") return;
    st.pollTimer = env.setTimeout(function () { st.pollTimer = null; poll(); },
                                  st.conn === "loading" || updating() ? LOADING_MS : POLL_MS);
  }

  function armTick() {
    clearTick();
    if (hidden()) return;
    st.tickTimer = env.setTimeout(function () {
      st.tickTimer = null;
      if (hidden()) return;
      updateAges();
      chrome();
      armTick();
    }, TICK_MS);
  }

  /* ---- requests ---- */

  /* SPEC-0428: an old `#token=` bookmark still works: the fragment is dropped, never used. */
  function dropFragmentToken() {
    var hash = String(env.location.hash || "");
    if (/(^#|&)token=/.test(hash)) {
      env.history.replaceState(null, "", env.location.pathname + env.location.search);
    }
    try { if (env.storage && env.storage.removeItem) env.storage.removeItem(OLD_TOKEN_KEY); } catch (e) { /* none */ }
  }

  function headers() {
    var h = {};
    if (st.rev) h["If-None-Match"] = '"' + st.rev + '"';
    return h;
  }

  function noteDate(res) {
    var local = env.now();
    var raw = res.headers && res.headers.get ? res.headers.get("Date") : null;
    var ms = raw ? Date.parse(raw) : NaN;
    st.anchor = { server: isFinite(ms) ? ms : local, local: local };
    st.lastOk = local;
    st.conn = "ok";
    st.code = null;
  }

  /* The one place a snapshot reaches the screen, from a poll or the stream: one whose rev is
     already shown is ignored, so the two paths cannot fight. */
  function applySnapshot(body) {
    var rev = typeof body.rev === "string" ? body.rev : null;
    if (rev !== null && rev === st.rev && st.snap) return false;
    var step = JSON.stringify((st.snap && st.snap.first_step) || null);
    st.snap = body;
    st.rev = rev;
    pruneGone(body);
    render();
    if (step !== JSON.stringify(body.first_step || null)) {     /* SPEC-0869: the empty pages */
      repaintRoad();
      ideas.repaint();
    }
    if (dv.cid) loadDrill();                 /* SPEC-0430: an open drilldown follows the queue */
    loadRoad("rev");                         /* SPEC-0635: as does an open roadmap */
    return true;
  }

  function failed() {
    if (lv.mode !== "live") st.conn = "error";   /* an open stream is the better witness */
  }

  async function request() {
    var r;
    try {
      r = await bounded("/api/snapshot", { cache: "no-store", credentials: "same-origin", headers: headers() },
                        READ_MS, function (res) {   /* SPEC-0663: a 503 may say "loading" */
                          return res.status === 200 || res.status === 503 ? readJson(res) : null;
                        });
    } catch (e) {
      failed();
      return;
    }
    var res = r.res;
    if (res.status === 304) {
      noteDate(res);
      kickStream();
    } else if (res.status === 200) {
      var body = r.val;
      if (!body || typeof body !== "object" || Array.isArray(body)) { failed(); return; }
      noteDate(res);
      applySnapshot(body);
      kickStream();
    } else if (res.status === 401 || res.status === 403) {
      st.conn = "denied";
      st.code = res.status;
    } else if (res.status === 503 && r.val && r.val.loading === true) {
      if (lv.mode !== "live") st.conn = "loading";   /* SPEC-0663 */
    } else {
      failed();
    }
  }

  /* SPEC-0434: a poll now, and one more after any poll already in flight (it may predate the
     change the caller wants to see). */
  function refetch() {
    if (st.inflight) return st.inflight.then(function () { return poll(); });
    return poll();
  }

  function poll() {
    clearPoll();
    if (hidden()) return Promise.resolve();
    if (st.inflight) return st.inflight;
    var p = request().catch(function () { failed(); }).then(function () {
      st.inflight = null;
      chrome();
      armPoll();
    });
    st.inflight = p;
    return p;
  }

  /* ---- the live stream (SPEC-0402) ---- */

  /* SPEC-0434: the chip says what is true now: an open stream silent for two heartbeats is
     "stalled"; failing requests with no stream are "offline". */
  function liveLabel() {
    if (onHome() && lostConn() !== "none" && !updating()) return "offline";
    if (onHome() && home.view() && home.view().trouble.dead) return "stopped";
    if (lv.mode === "live") return st.lastOk !== null && env.now() - st.lastOk > STALL_MS ? "stalled" : "live";
    if (st.conn === "error" || st.conn === "denied") return "offline";
    return lv.mode === "reconnecting" ? "reconnecting" : "polling";
  }

  function indicator() {
    var n = $("live");
    if (!n) return;
    var label = liveLabel();
    setText("live", label);
    ["live", "stalled", "polling", "reconnecting", "offline", "stopped"].forEach(function (c) { n.classList.toggle("is-" + c, c === label); });
  }

  function streamUrl() {
    return "/api/stream" + (st.rev ? "?rev=" + encodeURIComponent(st.rev) : "");
  }

  function streamHeaders() { return {}; }

  function clearLive() {
    lv.gen += 1;
    if (lv.ctrl) { try { lv.ctrl.abort(); } catch (e) { /* already closed */ } lv.ctrl = null; }
    if (lv.retryTimer !== null) { env.clearTimeout(lv.retryTimer); lv.retryTimer = null; }
    if (lv.dogTimer !== null) { env.clearTimeout(lv.dogTimer); lv.dogTimer = null; }
  }

  /* Any bytes from the stream (an event or a heartbeat) are a successful check, like a 304. */
  function sawData(gen) {
    if (lv.dogTimer !== null) env.clearTimeout(lv.dogTimer);
    lv.dogTimer = env.setTimeout(function () { lv.dogTimer = null; streamFailed(gen); }, WATCHDOG_MS);
    st.lastOk = env.now();
    st.conn = "ok";
    st.code = null;
  }

  function onStreamSnapshot(raw) {
    var body = null;
    try { body = JSON.parse(raw); } catch (e) { body = null; }
    if (!body || typeof body !== "object" || Array.isArray(body)) return;
    var gen = typeof body.generated_at === "string" ? Date.parse(body.generated_at) : NaN;
    /* no Date header on a stream: keep the server-clock anchor moving, never behind the build */
    st.anchor = { server: isFinite(gen) ? Math.max(gen, serverNow()) : serverNow(), local: env.now() };
    applySnapshot(body);
  }

  function streamFailed(gen) {
    if (gen !== lv.gen) return;
    var wasLive = lv.mode === "live";
    clearLive();
    lv.mode = "polling";
    lv.failed = true;
    indicator();
    if (hidden()) return;
    if (wasLive) poll();                     /* polling takes over at once and re-arms; a failed
                                                retry changes nothing, the poll chain never stopped */
    lv.retryTimer = env.setTimeout(function () {
      lv.retryTimer = null;
      openStream();
    }, lv.backoff);
    lv.backoff = Math.min(BACKOFF_MAX_MS, lv.backoff * 2);
  }

  /* SPEC-0434: a poll that succeeds while the stream is down waiting for its retry means the
     server is back: retry now (at most once per BACKOFF_MIN_MS, so a server that accepts and
     drops streams cannot spin the page). */
  function kickStream() {
    if (!env.live || hidden() || lv.mode !== "polling" || lv.retryTimer === null) return;
    if (lv.openedAt !== null && env.now() - lv.openedAt < BACKOFF_MIN_MS) return;
    openStream();                            /* the backoff keeps growing if this one fails too */
  }

  async function openStream() {
    if (!env.live || hidden()) return;
    clearLive();
    var gen = lv.gen;
    var again = lv.failed;
    lv.mode = again ? "reconnecting" : "polling";
    lv.openedAt = env.now();
    indicator();
    var ctrl = env.abort();
    lv.ctrl = ctrl;
    /* SPEC-0434: an open that never answers fails over like a silent stream */
    lv.dogTimer = env.setTimeout(function () { lv.dogTimer = null; streamFailed(gen); }, READ_MS);
    var res;
    try {
      res = await env.fetch(streamUrl(), { cache: "no-store", credentials: "same-origin",
                                           headers: streamHeaders(), signal: ctrl.signal });
    } catch (e) {
      return streamFailed(gen);
    }
    if (gen !== lv.gen) return;
    if (res.status !== 200 || !res.body || !res.body.getReader) return streamFailed(gen);
    lv.mode = "live";
    lv.backoff = BACKOFF_MIN_MS;
    clearPoll();                             /* the stream carries updates now */
    sawData(gen);
    chrome();
    indicator();
    if (again) poll();                       /* SPEC-0434: a reconnect re-fetches the snapshot too */
    var dec = new TextDecoder();
    var parser = createSseParser({
      event: function (ev) { if (ev.type === "snapshot") onStreamSnapshot(ev.data); }
    });
    var reader = res.body.getReader();
    try {
      for (;;) {
        var r = await reader.read();
        if (gen !== lv.gen) return;
        if (r.done) break;
        sawData(gen);
        parser.push(dec.decode(r.value, { stream: true }));
      }
    } catch (e) { /* a dropped connection is a failure like any other */ }
    streamFailed(gen);
  }

  /* ---- the queue roadmap (SPEC-0635) ---- */
  var ROAD_MS = 60000, ROAD_RETRY_MS = 6000;     /* the retry: past the server's default refresh_s */
  var UNMAPPED = "Some projects, waits and counts are missing: the project map could not be built.";
  var rd = { open: false, gen: 0, etag: null, inflight: null, again: false, timer: null, view: null,
             framed: false, doc: null, hash: "", pick: null, from: null, want: null,
             key: null,               /* SPEC-0789: the block the address asks for, not yet selected */
             pending: new Set() };          /* SPEC-0717: the ideas whose apply is in flight */
  var SVG_NS = "http://www.w3.org/2000/svg";
  var planSeq = 0;                  /* SPEC-0724: the add previews, in the order they arrived */
  /* #/roadmap/<name> shows one project (SPEC-0690); an unknown name shows all */
  function roadParts() {
    var m = /^#\/roadmap\/([^&\/]+)(?:\/([^&\/]+))?$/.exec(String(env.location.hash || ""));
    try {
      return m ? [decodeURIComponent(m[1]), m[2] ? decodeURIComponent(m[2]) : null] : [null, null];
    } catch (e) { return [null, null]; }
  }
  function routeProject() { return roadParts()[0]; }
  /* SPEC-0789: #/roadmap/<project>/<SPEC-id> selects that block, lane head or epic card */
  function routeKey() {
    var parts = roadParts();
    return parts[1] ? parts[0] + "/" + parts[1] : null;
  }
  /* once, on the first document drawn for the address; a key that is not drawn selects nothing */
  function selectKey(plan) {
    var e = rd.key && plan.entries.get(rd.key);
    rd.key = null;
    if (!e) return;
    rd.view.open.add(e.button.nwLane);            /* a folded lane would hide the target */
    repaintRoad();
    select(e);
    backTo(e).focus();
  }
  function roadHash(name) { return "#/roadmap" + (name ? "/" + encodeURIComponent(name) : ""); }
  function routeIsRoad() { return /^#\/roadmap(?:\/[^&]*)?$/.test(String(env.location.hash || "")); }
  function clearRoadTimer() {
    if (rd.timer !== null) { env.clearTimeout(rd.timer); rd.timer = null; }
  }
  function routeRoad() {
    var open = routeIsRoad(), hash = String(env.location.hash || "");
    if (open === rd.open) {
      if (open && hash !== rd.hash) { rd.hash = hash; rd.key = routeKey(); turnRoad(); }
      return;
    }
    rd.hash = hash;
    rd.doc = rd.pick = rd.want = null;
    rd.key = open ? routeKey() : null;
    clearRoadTimer();
    rd.open = open;
    rd.gen += 1;                                  /* a response for the view that was left is dropped */
    rd.etag = rd.inflight = null;
    rd.again = false;
    rd.view = null;                               /* nothing selected, every lane folded */
    $("road-list").classList.remove("is-picking");
    if (!open) return;
    put("road-msg", [el("p", "muted", "Loading the roadmap\u2026")]);
    put("road-list", []);
    loadRoad();
  }
  /* one project view to another: from the held document, nothing selected */
  function turnRoad() {
    var view = rd.view, pick = rd.pick;
    rd.pick = null;
    if (!rd.doc || !view) return;
    unhover();
    view.selected = null;
    var plan = planRoad(rd.doc), e = pick && plan.entries.get(pick.then ? pick.key : pick);
    if (e) view.open.add(e.button.nwLane);            /* a folded lane would hide the target */
    patchRoad(plan);
    drawLines();
    if (!pick) return selectKey(plan);
    if (!e) return;
    if (pick.then) return pick.then(e);           /* SPEC-0717: it decides the focus itself */
    select(e);
    e.button.focus();
  }
  /* on entering the view, on a new snapshot rev ("rev") and every ROAD_MS while it is open */
  function loadRoad(why) {
    if (!rd.open || hidden()) return Promise.resolve();
    if (rd.inflight) {
      if (why === "rev") rd.again = true;         /* the one in flight may predate the change */
      return rd.inflight;
    }
    clearRoadTimer();
    var gen = rd.gen;
    var p = (async function () {
      var res, body = null, wait = ROAD_MS;
      try {
        var r = await bounded("/api/roadmap", { cache: "no-store", credentials: "same-origin",
                                                headers: rd.etag ? { "If-None-Match": rd.etag } : {} },
                              ROAD_READ_MS, function (x) { return x.status === 200 || x.status === 503 ? readJson(x) : null; });
        res = r.res; body = r.val;
      } catch (e) { res = { status: 0 }; }
      if (gen !== rd.gen) return;
      rd.inflight = null;
      var ok = res.status === 304, doc200 = null; /* a 304: the list stays as it is */
      if (res.status === 200 && body && body.summary && Array.isArray(body.sections)) {
        ok = true;
        rd.etag = res.headers.get("ETag");
        doc200 = body;
      }
      if (ok) {
        /* SPEC-0705, SPEC-0716: an old document, until a new one is built */
        if (doc200) {
          rd.from = doc200.restored === true || doc200.held === true ? clock(doc200.saved_at * 1000) : null;
        }
        showRoad(doc200, rd.from ? [el("p", "muted", "Data from " + rd.from + ", updating\u2026")] : []);
        if (rd.from) wait = LOADING_MS;
        else if (why === "rev") wait = ROAD_RETRY_MS;  /* the server may not have looked again yet */
      } else if (res.status === 503 && body && body.loading === true) {
        wait = LOADING_MS;                        /* SPEC-0663: a list on screen stays */
        showRoad(null, [el("p", "muted", "Loading the roadmap\u2026")].concat(roadFrom()));
      } else {
        showRoad(null, [el("p", "msg err", "Can't load the roadmap (" + (res.status || "unreachable") +
                                           (body && body.error ? ": " + body.error : "") + ").")]
                         .concat(roadFrom()));
      }
      if (rd.again) { rd.again = false; return loadRoad("rev"); }
      if (!hidden()) rd.timer = env.setTimeout(function () { rd.timer = null; loadRoad(); }, wait);
    })();
    rd.inflight = p;
    return p;
  }
  /* SPEC-0716: the list on screen is an old one: its time stays next to any other message */
  function roadFrom() {
    return rd.doc && rd.from ? [el("p", "muted", "Data from " + rd.from)] : [];
  }
  /* SPEC-0636: one response's writes (a new document, the message) with the reading position
     kept: the selected element, else the first block or head that stays in its lane and column,
     stays where it was. */
  function showRoad(d, msg) {
    if (d) rd.doc = d;
    var near = !!d && !!rd.want && nearIdea(rd.want);      /* SPEC-0717: before the paint */
    var plan = d ? planRoad(d) : null;
    var anchor = roadAnchor(plan);
    var before = anchor && anchor.getBoundingClientRect().top;
    if (plan) patchRoad(plan);
    put("road-msg", (rd.doc && !rd.doc.map ? [el("p", "msg warn", UNMAPPED)] : []).concat(msg));
    if (plan) drawLines();
    if (anchor && env.scrollBy) {
      var after = anchor.getBoundingClientRect().top;
      if (after !== before) env.scrollBy(0, after - before);
    }
    if (plan) { selectKey(plan); seekIdea(near); }
  }
  /* What is shown: one entry per block or epic (by key), the lanes, and what the reader chose. */
  function roadView() {
    if (!rd.view) {
      rd.view = { rows: new Map(), lanes: new Map(), sections: new Map(), order: [], selected: null,
                  open: new Set(), first: el("p", "road-first"), nav: roadNav(), project: null,
                  empty: el("p", "muted", "No unfinished work."), last: el("p", "road-last muted"),
                  panel: null,
                  /* SPEC-0706: the idea groups (their search, filter and page), the choices of
                     their folds and of the idea chains, the hover card and the key */
                  groups: new Map(), ideasShown: new Set(), ideasHidden: new Set(),
                  bare: null, hover: null, tip: null, patching: false, key: roadKey() };
    }
    return rd.view;
  }

  /* ---- the project selector: links when wide, a native select on a phone ---- */
  function roadNav() {
    var nav = { box: el("nav", "road-nav"), tabs: el("div", "road-tabs"), pick: el("select", "road-pick"),
                links: new Map(), options: new Map() };
    nav.box.setAttribute("aria-label", "Projects");
    nav.pick.setAttribute("aria-label", "Project");
    nav.pick.addEventListener("change", function () { env.location.hash = roadHash(nav.pick.value); });
    nav.box.appendChild(nav.tabs);
    nav.box.appendChild(nav.pick);
    return nav;
  }
  function projectName(name) { return name === "not recorded" ? "No project" : name; }
  function tag(p) { return ["pj pj-" + (p.slot === "none" ? "none" : "s" + (p.slot + 1)), projectName(p.name)]; }   /* slots are 0-7, .pj-sN 1-8 */
  function tagFor(model, name) {
    return tag(model.projects.find(function (p) { return p.name === name; }) || { name: name, slot: "none" });
  }
  function paintNav(model) {
    var nav = rd.view.nav, all = [{ name: "" }].concat(model.projects);
    var links = all.map(function (p) {
      var a = nav.links.get(p.name);
      if (!a) {
        a = button("", "road-tab", function () { env.location.hash = roadHash(p.name); });
        nav.links.set(p.name, a);
      }
      setCls(a, "road-tab" + (!p.name ? "" : p.slot === "none" || !p.items ? " is-plain" : " is-s" + (p.slot + 1)) +
                (p.name && !p.items ? " is-quiet" : ""));
      setParts(a, p.name ? [["road-tab-name", projectName(p.name)]]
        .concat(p.parked > 0 ? [["road-tab-count", p.parked + " parked"]] : []) : [["", "All projects"]]);
      if (p.name === (model.project || "")) setAttr(a, "aria-current", "page");
      else a.removeAttribute("aria-current");
      return a;
    });
    setKids(nav.tabs, links);
    var options = all.map(function (p) {
      var o = nav.options.get(p.name);
      if (!o) {
        o = el("option");
        o.value = p.name;
        nav.options.set(p.name, o);
      }
      setLine(o, p.name ? [projectName(p.name), p.parked > 0 ? p.parked + " parked" : "",
        p.running > 0 ? p.running + " running" : ""].filter(Boolean).join(", ") : "All projects");
      return o;
    });
    setKids(nav.pick, options);
    if (nav.pick.value !== (model.project || "")) nav.pick.value = model.project || "";
  }

  function specNo(id) { return String(id).replace(/^SPEC-/, ""); }
  function shortName(r) { return r.short_title || r.id; }
  function closable(r) { return !!(r.parts && r.parts.closable); }
  function liveState(r) { return !!r.state && ["MERGED", "HANDED_OFF", "ABANDONED"].indexOf(r.state) < 0; }
  function inTheWay(r) { return r.needs.length > 0 || r.cycle.length > 0 || r.section === "blocked"; }
  function hasWaits(b) { return !!(b.needs.length || b.remote_waits.length || b.other_waits.length); }
  /* `idea / spec`, each half unbroken; a campaign with neither shows its id */
  function numbers(b) {
    if (b.kind === "campaign" && b.idea_id === "none" && b.spec_id === "none") return [b.id];
    function half(v, kind, none) {
      return ["road-no", v === "none" ? none : v === "not recorded" || v === "conflict" ? kind + " " + v : v];
    }
    return [half(b.idea_id, "idea", "no idea"), " / ", half(b.spec_id, "spec", "no spec yet")];
  }

  /* ---- words and marks ---- */
  /* SPEC-0752: a campaign id is cut to its number; the suffix is the anchor (`store._CID_SUFFIX_RE`) */
  function shortIds(text) { return String(text).replace(/-\d{8}-[0-9a-f]{4}(?![\w-])/g, ""); }
  /* the names the painted waits stand for, so that `marks` does not say them again */
  function shownNames(m, project, needs, remote, other) {
    var out = new Set();
    function add(v) { if (v) out.add(shortIds(v)); }
    function target(t) { if (t) [t.id, t.idea_id, t.spec_id].forEach(add); }
    needs.forEach(function (id) { add(id); target(m.byId.get(project + "\n" + id)); });
    (remote || []).forEach(function (w) { add(w.ref); target(m.blocks.get(w.key)); });
    (other || []).forEach(function (w) { add(w.ref); });
    return out;
  }
  function blockNames(m, b) { return shownNames(m, b.project, b.needs, b.remote_waits, b.other_waits); }
  function runningWords(state) { return "Running: " + String(state).toLowerCase().replace(/_/g, " "); }
  function campaignWords(r) {
    if (r.section === "parked") return "Parked";
    if (r.section === "queued") return "Queued";
    return r.section === "running" ? runningWords(r.state) : null;
  }
  function cycleWords(r) { return r.cycle.length ? "In a cycle with " + r.cycle.map(specNo).join(", ") : null; }
  function blockWords(r) {
    var words = campaignWords(r) || cycleWords(r);
    if (words) return words;
    if (r.ticked_not_closed) return r.needs.length ? "Built, not closed" : "Built, needs closing";
    if (r.needs.length) return r.started ? "Started, nobody on it" : "Not started";
    if (r.section === "blocked") return "Blocked";
    if (r.section === "stopped") return "Stopped earlier";
    if (r.section === "unattended") {
      return r.state === "MERGED" || r.state === "HANDED_OFF" ? "Campaign merged, not closed"
        : "Started, nobody on it";
    }
    return r.section === "can_start" ? "Can start" : "Needs acceptance";
  }
  function epicWords(r) {
    var words = campaignWords(r) || cycleWords(r);
    if (words) return words;
    if (r.section === "blocked") return "Not started";
    return r.spec_status === "draft" || r.spec_status === "proposed" ? "Needs acceptance" : "";
  }
  function stateWords(r) {
    var words = r.kind === "epic" ? epicWords(r) : blockWords(r);
    if (r.section === "blocked" && (r.spec_status === "draft" || r.spec_status === "proposed")) {
      words += ", needs acceptance";
    }
    return words;
  }
  /* a block's words: the row's, else from its section; a wait the row misses still counts */
  function blockState(b) {
    var r = b.row, words;
    if (r) words = stateWords(r);
    else {
      words = { parked: "Parked", queued: "Queued", running: runningWords(b.state),
                stopped: "Stopped earlier", can_start: "Can start", needs_acceptance: "Needs acceptance",
                idea: "Idea", unattended: "Started, nobody on it",
                blocked: b.started ? "Started, nobody on it" : "Not started" }[b.section] || "";
    }
    if (hasWaits(b) && /^(Can start|Blocked)(,|$)/.test(words)) {
      var draft = r && (r.spec_status === "draft" || r.spec_status === "proposed");
      words = ((r || b).started ? "Started, nobody on it" : "Not started") + (draft ? ", needs acceptance" : "");
    }
    return words;
  }
  function blockClass(b) {
    var r = b.row, src = r || { state: b.state === "none" ? null : b.state, section: b.section, started: b.started };
    var live = liveState(src), waits = hasWaits(b);
    var go = !waits && !live && src.section !== "stopped" && src.section !== "idea" &&
             (r ? !inTheWay(r) : b.kind === "spec" && src.section === "can_start");
    return "road-block " + tone(src, go) + (b.kind === "idea" && !live ? " is-idea" : "") +
           (b.holds && !waits ? " is-blocker" : "");
  }
  /* `nw queue roadmap`'s own words, but a cycle reads as in the state words (SPEC-0691); `parts`
     is false where a bar or a card already says it. An ordinary wait on a name in `shown` is left
     out, and the others are named (SPEC-0752) */
  function marks(r, parts, shown) {
    var words = stateWords(r), waits = [], blocked = [];
    r.blocked_by.forEach(function (x) {
      if (x.indexOf("waiting on ") !== 0) { blocked.push(x); return; }
      var name = shortIds(x.slice("waiting on ".length).split(" ")[0]);
      if (!shown.has(name) && waits.indexOf(name) < 0) waits.push(name);
    });
    return [r.needs.length && (r.state === "QUEUED" || r.state === "WAITING") ? "queued" : null,
            words.indexOf("In a cycle") < 0 ? cycleWords(r) : null,
            r.park_reason ? "parked: " + r.park_reason : null,
            r.hold,
            waits.length ? "Waits for " + waits.join(", ") : null,
            blocked.length ? "blocked: " + blocked.join("; ") : null,
            r.ticked_not_closed && words.indexOf("Built") !== 0 ? "ticked, not closed" : null,
            parts && r.parts ? r.parts.finished + "/" + r.parts.total + " parts finished" +
              (r.parts.rejected > 0 ? ", " + r.parts.rejected + " rejected" : "") : null,
            r.action && r.action.requested_at ? "close requested" : null,
            r.note].filter(Boolean).map(shortIds);
  }
  function tone(r, go) {
    var live = liveState(r) && { running: "is-running", parked: "is-parked", queued: "is-queued" }[r.section];
    return (live || (go ? "is-go" : "")) + (r.started ? "" : " is-new");
  }

  /* ---- patching: only what differs from the page is written ---- */
  function setLine(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }
  function setKids(host, nodes) {
    var shown = host.children;
    if (shown.length === nodes.length && nodes.every(function (n, i) { return shown[i] === n; })) return;
    host.replaceChildren.apply(host, nodes);
  }
  function setCls(node, cls) {
    if (node.nwCls === cls) return;
    (node.nwCls || "").split(" ").forEach(function (c) { if (c) node.classList.remove(c); });
    cls.split(" ").forEach(function (c) { if (c) node.classList.add(c); });
    node.nwCls = cls;
  }
  function setAttr(node, name, value) {
    if (node.getAttribute(name) !== value) node.setAttribute(name, value);
  }
  /* `[class, text or parts]` as spans (a plain string is text) */
  function build(p, tagName) {
    if (typeof p === "string") return doc.createTextNode(p);
    var node = el(tagName || "span", p[0], Array.isArray(p[1]) ? undefined : p[1]);
    if (Array.isArray(p[1])) p[1].forEach(function (c) { node.appendChild(build(c)); });
    return node;
  }
  /* rebuilt only when they differ; the space keeps the words apart when read out */
  function setParts(node, parts) {
    var text = JSON.stringify(parts);
    if (node.nwParts === text) return;
    node.nwParts = text;
    var nodes = [];
    parts.forEach(function (p) { nodes.push(build(p), doc.createTextNode(" ")); });
    node.replaceChildren.apply(node, nodes);
  }
  /* a block's or an epic's elements: its buttons (block, head names, card) share the selection
     and the action area, which the panel shows */
  function roadEntry() {
    return { buttons: new Map(), shown: [], button: null, from: null, cell: null, cross: new Map(),
             block: null, epic: null, data: null,
             /* SPEC-0637: the action area, its open preview and the last result */
             act: el("div", "road-act"), actSig: null, id: null, action: null, preview: null,
             msg: null, busy: false };
  }
  function entryButton(e, slot) {
    var b = e.buttons.get(slot);
    if (b) return b;
    b = el("button");
    e.buttons.set(slot, b);
    b.setAttribute("type", "button");
    b.setAttribute("aria-pressed", "false");
    b.nwEntry = e;
    if (slot === "block") {                       /* SPEC-0706: the light and the card */
      b.addEventListener("mouseenter", function () { hover(b); });
      b.addEventListener("focus", function () { hover(b); });
      b.addEventListener("mouseleave", function () { unhover(b); });
      b.addEventListener("blur", function () { unhover(b); });
    }
    b.addEventListener("click", function (ev) {
      unhover();
      choseBlock(e);
      e.from = b;
      if (rd.view.selected === e) select(null);
      else {
        select(e);
        if (ev && ev.detail === 0) rd.view.panel.box.focus();    /* a keyboard click */
      }
    });
    return b;
  }
  /* where focus goes back to: the one activated, else the block, else the first that is shown */
  function backTo(e) {
    var block = e.buttons.get("block");
    if (e.shown.indexOf(e.from) >= 0) return e.from;
    return e.shown.indexOf(block) >= 0 ? block : e.shown[0];
  }
  /* Match the new document to the shown entries; nothing on the page is written here. */
  function planRoad(d) {
    var view = roadView(), model = lanesLib.model(d, routeProject());
    var entries = new Map(), taken = new Set(), spots = [], places = new Map();
    function rowOf(key) {
      var b = model.blocks.get(key), ep = model.epics.get(key);
      return (b && b.row) || (ep && ep.row) || null;
    }
    /* a key changed (a campaign gained a spec id, a second loose campaign): same campaign */
    var vanished = new Map();
    view.rows.forEach(function (e, key) {
      if (e.data && e.data.campaign && !model.blocks.has(key) && !model.epics.has(key)) {
        vanished.set(e.data.campaign, e);
      }
    });
    function spot(key, slot, lane, col) {
      var e = entries.get(key);
      if (!e) {
        var r = rowOf(key);
        e = view.rows.get(key) || (r && r.campaign && vanished.get(r.campaign)) || null;
        if (!e || taken.has(e)) e = roadEntry();
        entries.set(key, e);
        taken.add(e);
      }
      var b = entryButton(e, slot);
      spots.push({ entry: e, button: b, lane: lane, place: lane + ":" + col });
      places.set(b, lane + ":" + col);
    }
    model.views.forEach(function (v) {
      v.lanes.forEach(function (lane) {
        lane.epics.forEach(function (ep) { spot(ep.key, "head:" + v.name, lane.key, "head"); });
        if (lane.graph) {
          lane.graph.columns.forEach(function (cells, i) {
            cells.forEach(function (c) { if (c.key) spot(c.key, "block", lane.key, i); });
          });
        }
        lane.solo.forEach(function (key) { spot(key, "block", lane.key, "solo"); });
      });
      v.quiet.forEach(function (key) { spot(key, "block", v.name + "|quiet", "solo"); });
      v.cards.forEach(function (c) { spot(c.epic.key, "card", v.name + "|closing", "card"); });
    });
    entries.forEach(function (e) {                /* the block, else the first of its buttons */
      var mine = spots.filter(function (s) { return s.entry === e; });
      var main = mine.find(function (s) { return s.button === e.buttons.get("block"); }) || mine[0];
      e.button = main.button;
      e.button.nwLane = main.lane;
    });
    return { d: d, model: model, entries: entries, spots: spots, places: places };
  }
  function onScreen(button) {
    var top = $("topbar").getBoundingClientRect().bottom, bottom = env.innerHeight ? env.innerHeight() : 0;
    var box = button.getBoundingClientRect();
    return box.bottom > top && box.top < bottom;
  }
  /* The button that keeps its place on the screen. Without a plan nothing moves. */
  function roadAnchor(plan) {
    var view = rd.view;
    if (!view) return null;
    var chosen = view.selected && backTo(view.selected);
    if (chosen && (!plan || plan.places.has(chosen)) && onScreen(chosen)) return chosen;
    return view.order.find(function (b) {
      return onScreen(b) && (!plan || plan.places.get(b) === b.nwPlace);
    }) || null;
  }

  function roadLane(key) {
    var lane = { box: el("section", "road-lane"), head: el("div", "road-head"), title: el("h3"),
                 fold: null, epics: new Map(), counts: el("p", "road-counts muted"),
                 body: el("div", "road-body"), scroll: el("div", "road-scroll"),
                 graph: el("div", "road-graph"), solo: el("div", "road-solo"),
                 cards: el("div", "road-cards"), svg: doc.createElementNS(SVG_NS, "svg"),
                 cols: [], gaps: new Map(), edges: [], drawn: null };
    lane.svg.setAttribute("aria-hidden", "true");
    lane.svg.classList.add("road-lines");
    lane.scroll.appendChild(lane.graph);
    lane.fold = button("Show", "road-fold", function () {
      var view = rd.view;
      if (view.open.has(key)) view.open.delete(key); else view.open.add(key);
      paintFold(lane, key);
      drawLines();
    });
    return lane;
  }
  function paintFold(lane, key) {
    var open = rd.view.open.has(key);
    setLine(lane.fold, open ? "Hide" : "Show");
    setAttr(lane.fold, "aria-expanded", String(open));
    setCls(lane.box, "road-lane" + (/\|closing$/.test(key) ? " is-closing" : "") + (open ? " is-open" : ""));
  }
  /* the block's button, in a cell with a link per wait on another project */
  function paintBlock(e, plan, extra, wide, narrow) {
    var m = plan.model, b = e.block, button = e.buttons.get("block");
    var parts = [["road-id", numbers(b)], ["road-title", b.short_title]];
    var words = blockState(b);
    var time = b.row ? namesLib.landsText(b.row.forecast) : null;     /* SPEC-0777 */
    if (words) parts.push(["road-state", words + (time ? ", lands " + time : "")]);
    if (b.row) marks(b.row, true, blockNames(m, b)).forEach(function (x) { parts.push(["road-mark", x]); });
    if (b.holds && !hasWaits(b)) parts.push(["road-holds", "Holds up " + b.holds]);
    if (extra) parts.push(["road-epic muted", extra]);
    function named(cls, ids) {
      if (!ids.length) return;
      var list = ["Waits for "];
      ids.forEach(function (id, i) {
        var t = m.byId.get(b.project + "\n" + id);
        if (i) list.push(", ");
        list.push.apply(list, t ? numbers(t) : [id]);
      });
      parts.push([cls, list]);
    }
    named("road-wait is-wide", wide);
    named("road-wait is-narrow", narrow);
    b.other_waits.forEach(function (w) {
      parts.push(["road-wait", "Waits for " + shortIds(w.ref) + " (" + shortIds(w.why) + ")"]);
    });
    setParts(button, parts);
    setCls(button, blockClass(b));
    if (!b.remote_waits.length) return button;
    var cell = e.cell || (e.cell = el("div", "road-cell"));
    setKids(cell, [button].concat(b.remote_waits.map(function (w) {
      var a = e.cross.get(w.key);
      if (!a) {
        a = crossLink(w);
        e.cross.set(w.key, a);
      }
      var t = m.blocks.get(w.key);
      setParts(a, [["", "Waits for"], tagFor(m, w.project), ["road-id", t ? numbers(t) : [shortIds(w.ref)]]]);
      return a;
    })));
    return cell;
  }
  function crossLink(wait) {
    return button("", "road-cross", function () {
      rd.pick = wait.key;
      unwant(function () { return true; });       /* SPEC-0717: the reader chose another block */
      env.location.hash = roadHash(wait.project);
    });
  }
  /* one epic of a lane head: name, words, bar and counts */
  function paintEpic(lane, v, ep, plan) {
    var r = ep.row, e = plan.entries.get(ep.key), name = e.buttons.get("head:" + v.name);
    var x = lane.epics.get(ep.key);
    if (!x) {
      x = { title: el("h3"), words: el("p", "road-words"), bar: el("div", "road-bar"),
            counts: el("p", "road-counts muted"), also: el("p", "road-also muted") };
      x.bar.setAttribute("role", "img");
      lane.epics.set(ep.key, x);
    }
    setParts(name, (ep.project !== v.name ? [tagFor(plan.model, ep.project)] : [])
      .concat([["road-id", "Epic " + ep.id], ["road-title", ep.short_title]]));
    setCls(name, "road-name" + (r ? " " + tone(r, false) : ""));
    var words = [];
    if (r) {
      if (stateWords(r)) words.push(["road-state", stateWords(r)]);
      var shown = shownNames(plan.model, r.project, r.needs);
      marks(r, false, shown).forEach(function (m) { words.push(["road-mark", m]); });
      if (r.needs.length) words.push(["road-wait", "Waits for " + r.needs.map(specNo).join(", ")]);
    }
    setParts(x.words, words);
    setKids(x.title, [name]);
    var on = ep.started || 0, sig = ep.finished + "," + on + "," + ep.total;
    if (x.bar.nwSig !== sig) {           /* one segment a part: widths without inline styles */
      x.bar.nwSig = sig;
      var segs = [];
      for (var i = 0; i < ep.total; i += 1) segs.push(el("i", i < ep.finished ? "is-finished" : i < ep.finished + on ? "is-started" : "is-rest"));
      x.bar.replaceChildren.apply(x.bar, segs);
    }
    var rest = lanesLib.restWords(ep);
    setAttr(x.bar, "aria-label", [ep.finished + " finished", rest].filter(Boolean).join(", "));
    setParts(x.counts, [["road-count", lanesLib.countWords(ep)]].concat(rest ? [["road-rest", rest]] : []));
    var open = r ? lanesLib.openChildren(plan.model.epicRows, r) : [];
    var also = open.length ? "Also waits for " + open.map(shortName).join(", ") : "";
    setLine(x.also, also);
    return [x.title, x.words, x.bar, x.counts].concat(also ? [x.also] : []);
  }
  function paintPlain(lane, name, count) {
    setLine(lane.title, name);
    setLine(lane.counts, count);
    return [lane.title, lane.fold, lane.counts];
  }
  /* does a drawn line show, or imply through others, that `to` needs `from` */
  function shows(edges, from, to) {
    var seen = new Set([from]), todo = [from];
    while (todo.length) {
      var k = todo.pop();
      edges.forEach(function (x) {
        if (x.from === k && !seen.has(x.to)) { seen.add(x.to); todo.push(x.to); }
      });
    }
    return seen.has(to);
  }
  function paintGraph(lane, spec, v, plan) {
    var m = plan.model, epicLane = spec.epics.length > 0;
    function block(key) {
      var e = plan.entries.get(key), b = e.block;
      var written = b.needs.filter(function (id) {
        var t = m.byId.get(b.project + "\n" + id);
        return !t || !shows(spec.graph.edges, t.key, key);
      });
      var none = b.epic === "not recorded" || b.epic === "conflict" ? "epic " + b.epic : "no epic";
      return paintBlock(e, plan, epicLane && !b.own ? none : "", written, b.needs);
    }
    var gaps = new Map(), colOf = new Map();
    spec.graph.columns.forEach(function (cells, i) {
      cells.forEach(function (cell) { if (cell.key) colOf.set(cell.key, i); });
    });
    lane.edges = spec.graph.edges.map(function (x) {
      var from = plan.entries.get(x.from);
      return { from: from.buttons.get("block"), to: plan.entries.get(x.to).buttons.get("block"),
               col: colOf.get(x.from), gaps: [],
               heavy: !!from.block.holds && !hasWaits(from.block) };
    });
    var cols = spec.graph.columns.map(function (cells, i) {
      var col = lane.cols[i] || (lane.cols[i] = el("div", "road-col"));
      setKids(col, cells.map(function (cell) {
        if (cell.key) return block(cell.key);
        var x = spec.graph.edges[cell.gap], id = JSON.stringify([x.from, x.to, i]);
        var gap = lane.gaps.get(id) || el("span", "road-gap");
        gaps.set(id, gap);
        lane.edges[cell.gap].gaps.push(gap);
        return gap;
      }));
      return col;
    });
    lane.gaps = gaps;
    while (cols.length && cols.length < 4) {      /* at least four, so that blocks stay narrow */
      var i = cols.length;
      var pad = lane.cols[i] || (lane.cols[i] = el("div", "road-col"));
      setKids(pad, []);
      cols.push(pad);
    }
    lane.count = cols.length;
    setCls(lane.graph, "road-graph" + (lane.count > lanesLib.WRAP ? " is-wrapped" : ""));
    setKids(lane.graph, cols.length ? [lane.svg].concat(cols) : []);
    return cols.length ? [lane.scroll] : [];
  }
  /* blocks with no lines between them; `quiet` ones name their epic */
  function epicNote(ep) {
    var p = (ep.row && ep.row.progress) || ep;        /* the count its card shows */
    return "Epic " + ep.short_title + (p.total ? ", " + p.finished + " of " + p.total : "");
  }
  function paintSolo(lane, keys, plan, quiet) {
    lane.edges = [];
    setKids(lane.solo, keys.map(function (key) {
      var e = plan.entries.get(key), b = e.block;
      var extra = quiet && b.own && b.own !== b.key ? epicNote(plan.model.epics.get(b.own)) : "";
      return paintBlock(e, plan, extra, [], b.needs);
    }));
    return [lane.solo];
  }
  function paintCards(lane, cards, plan) {
    lane.edges = [];
    setKids(lane.cards, cards.map(function (c) {
      var r = c.epic.row, button = plan.entries.get(c.epic.key).buttons.get("card");
      var parts = [["road-title", c.epic.short_title], ["road-words-card", c.words]];
      if (r) {
        if (stateWords(r)) parts.push(["road-state", stateWords(r)]);
        var shown = shownNames(plan.model, r.project, r.needs);
        marks(r, false, shown).forEach(function (m) { parts.push(["road-mark", m]); });
        if (r.needs.length) parts.push(["road-wait", "Waits for " + r.needs.map(specNo).join(", ")]);
      }
      setParts(button, parts);
      setCls(button, "road-card " + (!r ? "" : liveState(r) ? tone(r, false) : closable(r) ? "is-go" : ""));
      return button;
    }));
    return [lane.cards];
  }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
  /* a project's heading, lanes, "No dependencies" and "Epics to close" */
  function paintProject(v, plan, lanes, step) {
    var view = rd.view, section = view.sections.get(v.name);
    if (!section) {
      section = { box: el("div", "road-group"), head: el("h2", "road-group-head"),
                  nothing: el("p", "muted", "Nothing running or queued.") };
      view.sections.set(v.name, section);
    }
    var counts = [["running", v.running], ["parked", v.parked], ["queued", v.queued]]
      .filter(function (c) { return c[1] > 0; }).map(function (c) { return c[1] + " " + c[0]; });
    setParts(section.head, [tag(v), ["road-group-counts muted", counts.join(", ") || "nothing running"]]);
    function laneFor(key, paint) {
      var lane = view.lanes.get(key) || roadLane(key);
      lanes.set(key, lane);
      paintFold(lane, key);
      var made = paint(lane);
      setKids(lane.head, made[0]);
      setKids(lane.body, made[1]);
      setKids(lane.box, made[0].length ? [lane.head, lane.body] : [lane.body]);
      return lane.box;
    }
    var boxes = v.lanes.map(function (spec) {
      return laneFor(spec.key, function (lane) {
        var head = [];
        if (spec.epics.length) {
          spec.epics.forEach(function (ep) { head = head.concat(paintEpic(lane, v, ep, plan)); });
          head.splice(1, 0, lane.fold);
        } else head = paintPlain(lane, "No epic", "Not part of an epic");
        var body = spec.graph ? paintGraph(lane, spec, v, plan) : paintSolo(lane, spec.solo, plan, false);
        return [head, body];
      });
    });
    if (v.quiet.length) {
      boxes.push(laneFor(v.name + "|quiet", function (lane) {
        return [paintPlain(lane, "No dependencies", plural(v.quiet.length, "item", "items") + ", in no order"),
                paintSolo(lane, v.quiet, plan, true)];
      }));
    }
    if (v.cards.length) {
      boxes.push(laneFor(v.name + "|closing", function (lane) {
        var ready = v.cards.filter(function (c) { return c.ready; }).length;
        var waiting = v.cards.filter(function (c) { return c.waiting; }).length;
        var unready = v.cards.length - ready - waiting;
        return [paintPlain(lane, "Epics to close", [plural(ready, "epic", "epics") + " ready",
          waiting ? waiting + " waiting" : "", unready ? unready + " not ready" : ""]
          .filter(Boolean).join(", ")), paintCards(lane, v.cards, plan)];
      }));
    }
    if (!boxes.length) {
      boxes.push(section.nothing);
      if (step.node) { boxes.push(step.node); step.node = null; }
    }
    var group = view.groups.get(v.name);          /* SPEC-0717: an open card keeps its group */
    if (v.ideas.length || (group && group.card)) boxes.push(paintIdeas(v.name, v.ideas));
    setKids(section.box, [section.head].concat(boxes));
    return section.box;
  }
  /* what the reader chose changed: the held document is painted again */
  function repaintRoad() {
    if (!rd.doc || !rd.view) return;
    patchRoad(planRoad(rd.doc));
    drawLines();
  }
  /* ---- SPEC-0706: ideas without a spec ---- */
  var IDEA_PAGE = 15, IDEA_PAGE_PHONE = 6;
  var IDEA_FILTERS = [
    ["ideas", "Ideas", function (i) { return !i.follow_up; }],
    ["explored", "Explored", function (i) { return i.explored && !i.follow_up; }],
    ["follow", "Review follow-ups", function (i) { return i.follow_up; }]];
  function roadPhone() {
    var w = env.innerWidth ? env.innerWidth() : 0;
    return w > 0 && w <= 760;
  }
  /* closed in All projects until shown, open in a project's own view until hidden */
  function ideasOpen(name) {
    var view = rd.view;
    return view.model.project === null ? view.ideasShown.has(name) : !view.ideasHidden.has(name);
  }
  function ideaGroup(name) {
    var g = rd.view.groups.get(name);
    if (g) return g;
    g = { name: name, box: el("section", "road-ideas"), head: el("div", "road-ideas-head"),
          count: el("p", "road-counts muted"), body: el("div", "road-ideas-body"),
          bar: el("div", "road-ideas-bar"), find: el("input", "road-idea-find"),
          grid: el("ul", "road-idea-grid"), none: el("p", "muted"), foot: el("div", "road-idea-foot"),
          range: el("span", "muted"), q: "", only: "ideas", page: 0, list: [], sig: null, card: null };
    rd.view.groups.set(name, g);
    g.fold = button("Show", "road-ideas-fold", function () {
      var view = rd.view, all = view.model.project === null;
      var set = all ? view.ideasShown : view.ideasHidden;
      if (set.has(name)) set.delete(name); else set.add(name);
      paintIdeas(name, g.list);
      paintFirst();
    });
    [el("h3", "", "Ideas without a spec"), g.count, g.fold].forEach(function (n) { g.head.appendChild(n); });
    g.find.setAttribute("type", "search");
    g.find.setAttribute("placeholder", "Find an idea");
    g.find.setAttribute("aria-label", "Find an idea in " + name);
    g.find.addEventListener("input", function () {
      g.q = g.find.value;
      g.page = 0;
      paintIdeas(name, g.list);
    });
    g.bar.appendChild(g.find);
    g.tabs = IDEA_FILTERS.map(function (f) {
      var tab = button("", "road-idea-tab", function () {
        g.only = f[0];
        g.page = 0;
        paintIdeas(name, g.list);
      });
      g.bar.appendChild(tab);
      return tab;
    });
    function turn(by, other) {
      return function () {
        g.page += by;
        paintIdeas(name, g.list);
        /* a button at its end is disabled: the focus would be lost */
        var mine = by < 0 ? g.newer : g.older;
        if (mine.disabled && doc.activeElement === mine) other().focus({ preventScroll: true });
      };
    }
    g.newer = button("Newer", "road-idea-step", turn(-1, function () { return g.older; }));
    g.older = button("Older", "road-idea-step", turn(1, function () { return g.newer; }));
    [g.newer, g.range, g.older].forEach(function (n) { g.foot.appendChild(n); });
    [g.bar, g.grid, g.none, g.foot].forEach(function (n) { g.body.appendChild(n); });
    g.box.appendChild(g.head);
    g.box.appendChild(g.body);
    return g;
  }
  function ideaItem(g, i) {
    if (!i) {                                 /* holds a short last page's height */
      var gap = el("li", "road-idea is-gap");
      gap.setAttribute("aria-hidden", "true");
      return gap;
    }
    var li = el("li", "road-idea" + (i.explored ? " is-explored" : ""));
    li.setAttribute("title", i.title + ". " + (i.explored ? "Explored" : "Just noted") +
                             (i.updated ? ", last changed " + i.updated : ""));
    var host = li;
    if (i.action) {                           /* SPEC-0717: it opens the group's card */
      host = button("", "road-idea-open", function () {
        if (g.card && g.card.id === i.id) closeCard(g); else openCard(g, i);
      });
      host.nwIdea = i.id;
      host.nwGroup = g.name;
      li.nwButton = host;
      li.appendChild(host);
    }
    var no = el("span", "road-id");
    no.appendChild(i.action ? doc.createTextNode(i.id) : namesLib.ideaLink(doc, i.id));
    host.appendChild(no);
    host.appendChild(el("span", "road-title", i.title));
    return li;
  }
  function paintIdeas(name, list) {
    var g = ideaGroup(name), open = ideasOpen(name);
    g.list = list;
    setLine(g.count, list.filter(IDEA_FILTERS[0][2]).length + ", no order recorded");
    setLine(g.fold, open ? "Hide" : "Show");
    setAttr(g.fold, "aria-expanded", String(open));
    g.body.classList.toggle("hidden", !open);
    if (!open) {                                              /* a folded group builds no blocks */
      setKids(g.grid, []);
      g.sig = null;
      return g.box;
    }
    var chosen = [];
    IDEA_FILTERS.forEach(function (f, n) {
      var found = list.filter(f[2]), tab = g.tabs[n];
      setLine(tab, f[1] + " " + found.length);
      setAttr(tab, "aria-pressed", String(g.only === f[0]));
      tab.disabled = n > 0 && !found.length;
      if (g.only === f[0]) chosen = found;
    });
    var q = g.q.toLowerCase();
    var hits = !q ? chosen : chosen.filter(function (i) {
      return i.id.toLowerCase().indexOf(q) >= 0 || i.title.toLowerCase().indexOf(q) >= 0;
    });
    var size = g.size = roadPhone() ? IDEA_PAGE_PHONE : IDEA_PAGE;
    var paged = hits.length > size;
    g.page = Math.max(0, Math.min(g.page, Math.ceil(hits.length / size) - 1));
    var from = g.page * size, page = hits.slice(from, from + size);
    var slots = page.slice();
    while (paged && slots.length < size) slots.push(null);
    var sig = JSON.stringify(slots);
    if (sig !== g.sig) {
      var active = doc.activeElement, held = active && g.grid.contains(active) ? active.nwIdea : null;
      g.sig = sig;
      g.grid.replaceChildren.apply(g.grid, slots.map(function (i) { return ideaItem(g, i); }));
      var again = held && entryOf(g, held);
      if (again) again.focus({ preventScroll: true });
    }
    markEntries(g);
    setLine(g.none, hits.length ? "" : chosen.length ? "No idea matches." : "No ideas here.");
    g.grid.classList.toggle("hidden", !hits.length);
    g.none.classList.toggle("hidden", !!hits.length);
    g.foot.classList.toggle("hidden", !paged);
    if (paged) {
      g.newer.disabled = g.page === 0;
      g.older.disabled = from + size >= hits.length;
      setLine(g.range, (from + 1) + " to " + (from + page.length) + " of " + hits.length);
    }
    return g.box;
  }
  /* ---- SPEC-0717: the card of a group's idea, under the grid ---- */
  function entryOf(g, id) {
    var li = Array.from(g.grid.children).find(function (x) { return x.nwButton && x.nwButton.nwIdea === id; });
    return li ? li.nwButton : null;
  }
  function markEntries(g) {
    Array.from(g.grid.children).forEach(function (li) {
      var b = li.nwButton;
      if (b) setAttr(b, "aria-expanded", String(!!g.card && g.card.id === b.nwIdea));
    });
  }
  function openCard(g, i) {
    if (g.card) {                             /* another idea's card: the reader closed that one */
      var old = g.card.id;
      unwant(function (x) { return x === old; });
      dropCard(g);
    }
    var c = roadIdea(i.id), box = el("section", "road-idea-card");
    box.setAttribute("tabindex", "-1");
    box.setAttribute("aria-label", "Idea " + i.id);
    g.card = { id: i.id, box: box, title: el("p", "road-title-full", i.title) };
    var no = el("p", "road-id");
    no.appendChild(namesLib.ideaLink(doc, i.id));
    [no, g.card.title, c.node,
     button("Close", "road-idea-close", function () { closeCard(g); })].forEach(function (n) { box.appendChild(n); });
    g.body.appendChild(box);
    c.offer(true);
    markEntries(g);
    box.focus();                              /* scrolls it into view */
  }
  function dropCard(g) {
    if (!g.card) return;
    g.body.removeChild(g.card.box);
    g.card = null;
    markEntries(g);
    paintFirst();
  }
  /* by the reader */
  function closeCard(g) {
    var id = g.card.id;
    unwant(function (x) { return x === id; });
    dropCard(g);
    (entryOf(g, id) || g.find).focus();
  }
  /* Escape in a card or on its entry closes that card, and nothing else */
  function escapeCard() {
    var active = doc.activeElement, view = rd.view;
    if (!active || !view) return false;
    var g = Array.from(view.groups.values()).find(function (x) {
      return x.card && (x.card.box.contains(active) || (active.nwIdea === x.card.id && active.nwGroup === x.name));
    });
    if (g) closeCard(g);
    return !!g;
  }
  /* a new document: does each card's group still offer its idea */
  function syncCards(d) {
    var ideas = (d.map && d.ideas) || [];
    rd.view.groups.forEach(function (g) {
      if (!g.card) return;
      var id = g.card.id, c = ideaControls.get(id);
      var i = ideas.find(function (x) { return x.id === id && x.project === g.name; });
      if (i) setLine(g.card.title, i.title);
      c.offer(!!(i && i.action));
      if (!c.shows()) dropCard(g);
    });
  }

  /* ---- SPEC-0717: after a successful add, the idea's new block is selected ---- */
  function blockIdea(b) { return b.kind === "idea" ? b.id : b.idea_id; }
  /* the roadmap's holder of an idea's control */
  function roadIdea(id) {
    function applied(added, gen) {
      var kept = rd.pending.delete(id);          /* else the reader chose otherwise in flight */
      loadRoad("rev");
      if (!added || !kept || gen !== rd.gen) return;   /* gen: the roadmap was left since Confirm */
      rd.want = id;                              /* one at a time: the later add wins */
      seekIdea(nearIdea(id));                    /* the add may already be painted */
    }
    applied.at = function () { rd.pending.add(id); return rd.gen; };      /* at Confirm */
    var c = ideaQueueControl(id, applied);
    c.painted = paintFirst;                               /* SPEC-0724: its preview's slots */
    return c;
  }
  /* the focus is in the idea's card or panel, on its entry or block, or nowhere */
  function nearIdea(id) {
    var a = doc.activeElement, view = rd.view, c = ideaControls.get(id);
    if (!a || a === doc.body) return true;
    if (a.nwIdea === id || (c && c.node.contains(a))) return true;
    if (a.nwEntry && a.nwEntry.block && blockIdea(a.nwEntry.block) === id) return true;
    if (!view) return false;
    if (view.selected && view.panel && view.panel.idea === id && view.panel.box.contains(a)) return true;
    return Array.from(view.groups.values()).some(function (g) {
      return g.card && g.card.id === id && g.card.box.contains(a);
    });
  }
  /* the reader's choice ends what `ended(id)` names: the wanted idea, and one still in flight */
  function unwant(ended) {
    if (rd.want && ended(rd.want)) rd.want = null;
    rd.pending.forEach(function (id) { if (ended(id)) rd.pending.delete(id); });
  }
  /* the reader activates a block: closing an idea's panel, or choosing another, ends it */
  function choseBlock(e) {
    var view = rd.view;
    unwant(function (id) {
      return view.selected === e ? view.panel.idea === id : !e.block || blockIdea(e.block) !== id;
    });
  }
  /* by idea id, in every block: a key changes with the project or a spec id */
  function seekIdea(near) {
    var id = rd.want, view = rd.view;
    if (!id || !view || !view.model) return;
    var queued = Array.from(view.model.blocks.values()).filter(function (b) { return !b.action; });
    var b = queued.find(function (x) { return x.kind === "idea" && x.id === id; }) ||
            queued.find(function (x) { return x.idea_id === id; });
    if (!b) return;
    if (view.project !== null && b.project !== view.project) {
      rd.pick = { key: b.key, then: function (e) { if (rd.want === id) landIdea(e, id, near); } };
      env.location.hash = roadHash(b.project);
      return;
    }
    var e = view.rows.get(b.key);
    if (e && e.shown.length) landIdea(e, id, near);
  }
  function landIdea(e, id, near) {
    rd.want = null;
    rd.view.open.add(e.button.nwLane);
    repaintRoad();
    select(e);
    rd.view.groups.forEach(function (g) { if (g.card && g.card.id === id) dropCard(g); });
    if (near) e.button.focus();
  }

  /* the one line for the projects with nothing but ideas */
  function paintBare(model, step) {
    var view = rd.view;
    if (!view.bare) {
      view.bare = { box: el("div", "road-bare"), head: el("strong", "", "Nothing running or queued"),
                    entries: new Map() };
    }
    var bare = view.bare;
    setKids(bare.box, [bare.head].concat(step.node || [], model.bare.map(function (v) {
      var x = bare.entries.get(v.name);
      if (!x) {
        x = { box: el("span", "road-bare-project"), count: el("span", "muted"),
              tag: button("", "road-bare-tag", function () { env.location.hash = roadHash(v.name); }) };
        x.box.appendChild(x.tag);
        x.box.appendChild(x.count);
        bare.entries.set(v.name, x);
      }
      setParts(x.tag, [tag(v)]);
      var ideas = v.ideas.filter(IDEA_FILTERS[0][2]).length;
      setLine(x.count, ideas ? plural(ideas, "idea", "ideas")
        : plural(v.ideas.length, "follow-up", "follow-ups"));
      return x.box;
    })));
    return bare.box;
  }

  /* SPEC-0869: a new user's first step, made again only when it changes */
  function roadStep() {
    var view = rd.view, step = (st.snap && st.snap.first_step) || null, sig = JSON.stringify(step);
    if (sig !== view.stepSig) {
      view.stepSig = sig;
      view.step = namesLib.firstStep(doc, step);
    }
    return view.step;
  }

  /* ---- SPEC-0706: the key, and the card of the block under the pointer or the focus ---- */
  function roadKey() {
    var key = el("p", "road-key muted");
    [["arrow", "must finish first"], ["run", "running"], ["park", "parked"], ["go", "nothing in its way"],
     ["new", "not started"], ["idea", "idea"]].forEach(function (k) {
      var item = el("span", "road-key-item"), swatch = el("i", "road-swatch is-" + k[0]);
      swatch.setAttribute("aria-hidden", "true");
      item.appendChild(swatch);
      item.appendChild(doc.createTextNode(k[1]));
      key.appendChild(item);
    });
    return key;
  }
  function hover(b) {
    var view = rd.view;
    if (!view || view.patching || view.selected || roadPhone()) return;
    if (view.hover && view.hover.button === b) return;
    unhover();
    view.hover = { entry: b.nwEntry, button: b };
    $("road-list").appendChild(paintTip());
    b.setAttribute("aria-describedby", "road-tip");
    placeTip();
    paintSelection();
    drawLines();
  }
  /* without `b`, whatever is shown */
  function unhover(b) {
    var view = rd.view;
    if (!view || view.patching || !view.hover || (b && view.hover.button !== b)) return;
    view.hover.button.removeAttribute("aria-describedby");
    view.hover = null;
    var list = $("road-list");
    if (list.contains(view.tip)) list.removeChild(view.tip);
    paintSelection();
    drawLines();
  }
  function paintTip() {
    var view = rd.view, m = view.model, e = view.hover.entry, b = e.block, r = e.data;
    if (!view.tip) {
      view.tip = el("div", "road-tip");
      view.tip.id = "road-tip";
      view.tip.setAttribute("role", "tooltip");
    }
    function named(t, project) {
      var no = numbers(t).map(function (x) { return typeof x === "string" ? x : x[1]; }).join("");
      return project !== b.project ? project + " " + no : no;
    }
    var waits = b.needs.map(function (id) {
      var t = m.byId.get(b.project + "\n" + id);
      return t ? named(t, t.project) : id;
    }).concat(b.remote_waits.map(function (w) {
      var t = m.blocks.get(w.key);
      return t ? named(t, w.project) : w.project + " " + shortIds(w.ref);
    })).concat(b.other_waits.map(function (w) { return shortIds(w.ref); }));
    var held = b.waiters.map(function (k) { var t = m.blocks.get(k); return named(t, t.project); });
    if (held.length > 6) held = held.slice(0, 6).concat(["and " + (held.length - 6) + " more"]);
    var up = b.own && b.own !== b.key ? m.epics.get(b.own) : null;
    var epic = b.epic === "not recorded" || b.epic === "conflict" ? "epic " + b.epic
      : up ? "in epic " + up.short_title
      : b.epic && b.epic !== "none" && b.epic !== b.key ? "in epic " + b.epic.split("/").pop() : "no epic";
    var lines = [["road-tip-title", r ? r.title || r.id : b.title],
                 ["road-tip-line", [blockState(b), epic].filter(Boolean).join(", ")],
                 ["road-tip-line", "Waits for: " + (waits.join(", ") || "nothing")],
                 ["road-tip-line", "Holds up: " + (held.join(", ") || "nothing")]];
    if ([b.action, r && r.action].some(function (a) { return a && a.kind === "add"; })) {
      lines.push(["road-tip-line", "Select to add to the queue"]);          /* SPEC-0717 */
    }
    setParts(view.tip, lines);
    return view.tip;
  }
  /* below the block, above it when the window has no room below, inside the list's sides */
  function placeTip() {
    var view = rd.view, list = $("road-list");
    var box = list.getBoundingClientRect(), at = view.hover.button.getBoundingClientRect();
    var own = view.tip.getBoundingClientRect(), h = env.innerHeight ? env.innerHeight() : 0;
    var left = Math.max(0, Math.min(at.left - box.left, box.right - box.left - own.width));
    var top = at.bottom - box.top + 8;
    if (h && at.bottom + 8 + own.height > h) top = at.top - box.top - own.height - 8;
    placeAt(view.tip, left, top);
  }
  function patchRoad(plan) {
    var view = rd.view, d = plan.d, s = d.summary, m = plan.model, focus = doc.activeElement;
    /* a browser blurs what it re-inserts: that is not the reader leaving the block */
    view.patching = true;
    if (!focus || !$("road-list").contains(focus)) focus = null;
    var held = focus && view.panel && view.panel.box.contains(focus) ? focus : null;
    var scrolls = [];
    view.lanes.forEach(function (lane) { scrolls.push([lane.scroll, lane.scroll.scrollLeft]); });
    var own = m.project === null ? s : m.projects.find(function (p) { return p.name === m.project; });
    view.head = { slots: s.slots.free,                     /* `paintFirst` writes it, below */
      text: plural(m.clear, "item has", "items have") + " nothing in their way, " +
            m.waiting + (m.waiting === 1 ? " is" : " are") + " waiting, " +
            plural(m.closing, "epic is", "epics are") + " ready to close. " +
            own.running + " running, " + (own.queued ? own.queued + " queued" : "nothing queued") + ", " };
    setLine(view.last, (s.finished === null ? "unknown" : s.finished) + " finished \u00b7 open ideas: " + (s.ideas === null ? "unknown" : s.ideas));
    /* a row the project filter hides keeps its entry: a request in flight, its preview, its result */
    var kept = new Map(plan.entries);
    view.rows.forEach(function (e, key) {
      if (!kept.has(key) && (m.blocks.has(key) || m.epics.has(key))) kept.set(key, e);
    });
    view.rows = kept;
    view.model = m;
    view.accuracy = (d.forecast || {}).accuracy || null;
    view.project = m.project;
    view.specs = Array.from(m.blocks.values());
    kept.forEach(function (e, key) {
      e.key = key;
      e.block = m.blocks.get(key) || null;
      e.epic = m.epics.get(key) || null;
      e.data = (e.block && e.block.row) || (e.epic && e.epic.row) || null;
      e.id = e.data && e.data.id;
      e.action = (e.data && e.data.action) || null;
      e.shown = plan.spots.filter(function (x) { return x.entry === e; }).map(function (x) { return x.button; });
      if (e.preview && (!e.action || e.action.kind !== e.preview.kind)) e.preview = null;
      paintAct(e);
    });
    paintNav(m);
    syncCards(d);
    var lanes = new Map(), nodes = [view.nav.box, view.first, view.key];
    if (!m.views.length && !m.bare.length) {
      if (m.project !== null) setLine(view.empty, "Nothing running or queued.");
      else setLine(view.empty, "No unfinished work.");
      nodes.push(view.empty);
    }
    var step = { node: roadStep() };      /* SPEC-0869: said once, under the first empty line */
    if (!m.views.length && !m.bare.length && step.node) { nodes.push(step.node); step.node = null; }
    m.views.forEach(function (v) { nodes.push(paintProject(v, plan, lanes, step)); });
    if (m.bare.length) nodes.push(paintBare(m, step));
    nodes.push(view.last);
    view.lanes = lanes;
    view.order = plan.spots.map(function (x) {
      x.button.nwPlace = x.place;
      return x.button;
    });
    if (view.selected && plan.entries.get(view.selected.key) !== view.selected) view.selected = null;
    if (view.selected) nodes.push(paintPanel());
    if (view.hover) nodes.push(view.tip);
    setKids($("road-list"), nodes);
    paintFirst();
    paintSelection();
    scrolls.forEach(function (x) { if (x[0].scrollLeft !== x[1]) x[0].scrollLeft = x[1]; });
    restoreFocus(focus, held);
    view.patching = false;
    keepHover(plan);
  }
  /* SPEC-0724: in the list, and in nothing that is folded */
  function onScreen(node) {
    var list = $("road-list"), n = node;
    while (n && n !== list && !n.classList.contains("hidden")) n = n.parentNode;
    return n === list;
  }
  /* the first line. While an add preview is on screen, its free slots are those of the plan
     answer that arrived last, else the document's */
  function paintFirst() {
    var view = rd.view, latest = null;
    if (!view || !view.head) return;
    function take(pre, node) {
      if (pre && pre.res.slots && (!latest || pre.n > latest.n) && onScreen(node)) latest = pre;
    }
    if (view.selected) take(view.selected.preview, view.selected.act);
    ideaControls.forEach(function (c) { take(c.preview(), c.node); });
    var free = latest ? latest.res.slots.free : view.head.slots;
    setLine(view.first, view.head.text + plural(free, "free slot", "free slots") + ".");
  }
  /* the card stays while its block is drawn */
  function keepHover(plan) {
    var h = rd.view.hover;
    if (!h) return;
    if (plan.entries.get(h.entry.key) !== h.entry || !h.entry.block || rd.view.selected ||
        !$("road-list").contains(h.button)) {
      unhover();
      return;
    }
    paintTip();
    placeTip();
  }
  /* the element that had the focus, or what stands for it now */
  function restoreFocus(focus, held) {
    if (!focus) return;
    var list = $("road-list"), target = list.contains(focus) ? focus : null;
    if (!target && focus.nwEntry && rd.view.rows.get(focus.nwEntry.key) === focus.nwEntry) {
      target = backTo(focus.nwEntry);
    }
    if (!target && focus.nwIdea) {                  /* SPEC-0717: the entry was repainted */
      var group = rd.view.groups.get(focus.nwGroup);
      if (group && list.contains(group.box)) target = entryOf(group, focus.nwIdea);
    }
    if (!target && focus.nwControl && list.contains(focus.nwControl)) {
      target = findKey(focus.nwControl, focus.nwKey);
    }
    if (!target && held && rd.view.selected) {
      var panel = rd.view.panel;
      target = (focus.nwKey && (findKey(panel.box, focus.nwKey) || findKey(panel.box, "msg"))) ||
        (focus === panel.link && panel.newLink) || backTo(rd.view.selected);
    }
    if (target && doc.activeElement !== target) target.focus({ preventScroll: true });
  }

  /* ---- selection and the panel ---- */
  function select(e) {
    if (e) unhover();
    var view = rd.view, was = view.selected;
    view.selected = e;
    var anchor = (e || was) && backTo(e || was), before = anchor && anchor.getBoundingClientRect().top;
    /* only the panel moves: re-inserting the lanes would drop the focus and their scroll */
    var list = $("road-list");
    if (e) {
      var box = paintPanel();
      if (!list.contains(box)) list.appendChild(box);
    } else if (view.panel && list.contains(view.panel.box)) list.removeChild(view.panel.box);
    paintFirst();                               /* SPEC-0724: the previews on screen changed */
    paintSelection();
    drawLines();
    if (anchor && env.scrollBy) {
      var after = anchor.getBoundingClientRect().top;
      if (after !== before) env.scrollBy(0, after - before);
    }
  }
  function closePanel() {
    var was = rd.view && rd.view.selected;
    if (!was) return;
    var idea = rd.view.panel.idea;
    unwant(function (x) { return x === idea; });
    select(null);
    rd.view.patching = true;                    /* a closing, not a visit: no card (SPEC-0706) */
    backTo(was).focus({ preventScroll: true });
    rd.view.patching = false;
  }
  function paintPanel() {
    var view = rd.view, e = view.selected, m = view.model, b = e.block, ep = e.epic, r = e.data;
    if (!view.panel) {
      var box = el("aside", "road-panel"), close = button("Close", "road-close", closePanel);
      box.setAttribute("tabindex", "-1");
      box.setAttribute("aria-label", "Selected");
      view.panel = { box: box, info: el("div", "road-info"), close: close, link: null, newLink: null,
                     sig: null, idea: null };
    }
    var p = view.panel, project = (b || ep).project;
    /* rows name each other by id, within their project */
    var names = new Map();
    m.rows.forEach(function (o) { if (o.project === project) names.set(o.id, shortName(o)); });
    function list(ids) {
      return ids.map(function (id) { return specNo(id) + (names.has(id) ? " " + names.get(id) : ""); }).join("; ");
    }
    /* blocks as `numbers title`, tagged when of another project */
    function blocks(word, found) {
      var out = [word];
      found.forEach(function (t, i) {
        if (i) out.push("; ");
        if (typeof t === "string") { out.push(t); return; }
        if (t.project !== project) out.push(tagFor(m, t.project), " ");
        out.push.apply(out, numbers(t).concat([" " + t.short_title]));
      });
      return out;
    }
    var id = b ? numbers(b) : [ep.id];
    var words = b ? blockState(b) : r ? stateWords(r) : "";
    var lines = [["road-title-full", r ? r.title || r.id : (b || ep).title]];
    if (r) {
      var shown = b ? blockNames(m, b) : shownNames(m, r.project, r.needs);
      marks(r, true, shown).forEach(function (x) { lines.push(["road-mark", x]); });
      if (r.spec_status) lines.push(["", "Status: " + r.spec_status]);
    } else if (ep) lines.push(["", lanesLib.countWords(ep)]);
    var differ = b && r && (b.remote_waits.length || b.other_waits.length ||
                            b.needs.slice().sort().join() !== r.needs.slice().sort().join());
    if (r && !differ) lines.push(["", r.needs.length ? "Waits for " + list(r.needs) : "Nothing in its way"]);
    else if (b) {
      var found = b.needs.map(function (x) { return m.byId.get(b.project + "\n" + x) || x; })
        .concat(b.remote_waits.map(function (w) { return m.blocks.get(w.key) || shortIds(w.ref); }))
        .concat(b.other_waits.map(function (w) { return shortIds(w.ref) + " (" + shortIds(w.why) + ")"; }));
      lines.push(["", found.length ? blocks("Waits for ", found) : "Nothing in its way"]);
    }
    if (b && b.waiters.length) {
      lines.push(["road-frees", blocks("Holds up ", b.waiters.map(function (k) { return m.blocks.get(k); }))]);
    }
    if (r) {
      var also = r.also_needs.filter(function (x) { return r.needs.indexOf(x) < 0; });
      if (also.length) lines.push(["", "Also needs " + list(also)]);
    }
    if (r && r.parent) lines.push(["", "Part of: " + (r.parent.project ? r.parent.project + "/" : "") + r.parent.id
                                  + (r.parent.title ? " " + r.parent.title : "")]);
    else if (!r && b && b.own && b.own !== b.key) {
      var up = m.epics.get(b.own);
      lines.push(["", "Part of: " + up.id + " " + up.short_title]);
    }
    var forecast = r && r.forecast;
    var time = namesLib.landsText(forecast), why = time ? null : namesLib.noTimeText(forecast);
    if (time || why) {
      lines.push(["", time ? "Expected to land: " + time : "No time yet: " + why]);
      var changed = namesLib.changedText(forecast.changed, env.now());
      if (changed) lines.push(["", changed]);
      var past = time ? namesLib.pastText(view.accuracy, project) : null;
      if (past) lines.push(["", past]);
    }
    var tagged = view.project === null || project !== view.project;
    var top = (tagged ? [tagFor(m, project), " "] : []).concat([["road-panel-id", id], " ", ["road-state", words]]);
    var campaign = r && r.campaign;
    var own = b ? blockIdea(b) : "none";           /* SPEC-0789 */
    var ideaId = /^IDEA-\d+$/.test(own) ? own : ep && /^IDEA-\d+$/.test(ep.idea_id) ? ep.idea_id : null;
    var sig = JSON.stringify([top, lines, campaign, ideaId]);
    if (sig !== p.sig) {
      p.sig = sig;
      var head = build(["road-panel-head", top], "p");
      var nodes = [head].concat(lines.map(function (l) { return build(l, "p"); }));
      p.link = p.newLink;
      p.newLink = campaign ? link("Open campaign " + campaign, campaign) : null;
      if (ideaId) {
        var open = el("p"), ref = namesLib.ideaLink(doc, ideaId);
        ref.textContent = "Open " + ideaId;
        ref.nwKey = "idea-ref";                   /* a redraw keeps the focus on it */
        open.appendChild(ref);
        nodes.push(open);
      }
      if (p.newLink) nodes.push(p.newLink);
      p.info.replaceChildren.apply(p.info, nodes);
    }
    /* SPEC-0717: an idea block's Add to queue; on any block, what its idea's control still shows */
    var control = null;
    if (b) {
      var offer = b.kind === "idea" && !!b.action, idea = blockIdea(b);
      var c = offer ? roadIdea(idea) : ideaControls.get(idea);
      if (c) {
        c.offer(offer);
        if (c.shows()) control = c;
      }
    }
    p.idea = control ? blockIdea(b) : null;
    if (control) view.groups.forEach(function (g) { if (g.card && g.card.id === p.idea) dropCard(g); });
    setKids(p.box, [p.close, p.info].concat(control ? [control.node] : [], e.act));
    return p.box;
  }
  /* the chosen one, and for a block (an epic may be one) its whole chain lit, the rest dimmed;
     with none chosen, the chain of the block under the card, if it is more than the block */
  function paintSelection() {
    var view = rd.view, e = view.selected, at = e || (view.hover && view.hover.entry);
    var lit = at && at.block ? lanesLib.chain(view.specs, at.key) : new Set();
    var picking = e ? !!e.block : lit.size > 1;
    if (!picking) lit = new Set();
    view.rows.forEach(function (o) {
      o.shown.forEach(function (b) {
        setAttr(b, "aria-pressed", String(o === e));
        b.classList.toggle("is-selected", o === e);
        b.classList.toggle("is-lit", picking && lit.has(o.key));
      });
    });
    $("road-list").classList.toggle("is-picking", picking);
  }

  /* ---- the lines ---- */
  function drawLines() {
    if (!rd.view) return;
    rd.view.lanes.forEach(drawLane);
  }
  /* SPEC-0691: where each band of a wrapped graph passes to the next: the middle of the space
     between them, and one track per source block of the lines there, top source first */
  function bandBreaks(lane, origin) {
    var out = [], wrap = lanesLib.WRAP;
    function rects(from) {
      return lane.cols.slice(from, Math.min(from + wrap, lane.count))
        .map(function (c) { return c.getBoundingClientRect(); });
    }
    for (var next = wrap; next < lane.count; next += wrap) {
      var above = Math.max.apply(Math, rects(next - wrap).map(function (r) { return r.bottom; }));
      var below = Math.min.apply(Math, rects(next).map(function (r) { return r.top; }));
      var tracks = [];
      lane.edges.forEach(function (x) {
        if (x.col < next && x.col + x.gaps.length + 1 >= next && tracks.indexOf(x.from) < 0) tracks.push(x.from);
      });
      tracks.sort(function (p, q) {
        var a = p.getBoundingClientRect(), b = q.getBoundingClientRect();
        return a.top - b.top || a.left - b.left;
      });
      out.push({ mid: (above + below) / 2 - origin.top, tracks: tracks,
                 step: Math.min(6, 18 / Math.max(1, tracks.length - 1)) });
    }
    return out;
  }
  function drawLane(lane) {
    var origin = lane.graph.getBoundingClientRect(), paths = [], wrap = lanesLib.WRAP;
    var breaks = lane.edges.length ? bandBreaks(lane, origin) : [];
    function top(node) { return node.getBoundingClientRect().top; }
    /* lines that share a block are ordered by their next or previous point */
    function next(x) { return x.gaps[0] || x.to; }
    function previous(x) { return x.gaps[x.gaps.length - 1] || x.from; }
    function slot(list, edge, point) {
      var sorted = list.slice().sort(function (a, b) { return top(point(a)) - top(point(b)); });
      return (sorted.indexOf(edge) + 1) / (sorted.length + 1);
    }
    lane.edges.forEach(function (edge) {
      var a = edge.from.getBoundingClientRect(), b = edge.to.getBoundingClientRect();
      var out = lane.edges.filter(function (x) { return x.from === edge.from; });
      var into = lane.edges.filter(function (x) { return x.to === edge.to; });
      var px = a.right - origin.left, py = a.top - origin.top + a.height * slot(out, edge, next);
      var x2 = b.left - origin.left - 2, y2 = b.top - origin.top + b.height * slot(into, edge, previous);
      var d = "M" + px + " " + py, col = edge.col;
      /* to the next column; from the last one of a band, around through the margins */
      function reach(x, y) {
        var band = col % wrap === wrap - 1 ? breaks[(col + 1) / wrap - 1] : null;
        col += 1;
        if (!band) return "C" + (px + 30) + " " + py + " " + (x - 30) + " " + y + " " + x + " " + y;
        var t = band.tracks.indexOf(edge.from), off = 8 + t * band.step;
        var mid = band.mid + (t - (band.tracks.length - 1) / 2) * band.step;
        return "L" + (px + off) + " " + py + "L" + (px + off) + " " + mid + "L" + (x - off) + " " + mid +
               "L" + (x - off) + " " + y + "L" + x + " " + y;
      }
      edge.gaps.forEach(function (gap) {            /* flat through each column in between */
        var z = gap.getBoundingClientRect(), zx = z.left - origin.left, zy = z.top - origin.top + z.height / 2;
        d += reach(zx, zy) + "L" + (zx + z.width) + " " + zy;
        px = zx + z.width;
        py = zy;
      });
      d += reach(x2, y2);
      var lit = edge.from.classList.contains("is-lit") && edge.to.classList.contains("is-lit");
      var arrow = "M" + (x2 - 6) + " " + (y2 - 4) + "L" + x2 + " " + y2 + "L" + (x2 - 6) + " " + (y2 + 4);
      paths.push([d, lit, edge.heavy], [arrow, lit, edge.heavy]);
    });
    var sig = JSON.stringify(paths);
    if (sig === lane.drawn) return;
    lane.drawn = sig;
    lane.svg.replaceChildren.apply(lane.svg, paths.map(function (p) {
      var path = doc.createElementNS(SVG_NS, "path");
      path.setAttribute("d", p[0]);
      if (p[1]) path.classList.add("is-lit");
      if (p[2]) path.classList.add("is-heavy");
      return path;
    }));
  }
  function onRoadResize() {
    if (!rd.view || rd.framed) return;
    rd.framed = true;                                 /* at most once a frame */
    env.frame(function () {
      rd.framed = false;
      if (!rd.view) return;
      if (roadPhone()) unhover();
      var size = roadPhone() ? IDEA_PAGE_PHONE : IDEA_PAGE;
      rd.view.groups.forEach(function (g) {       /* SPEC-0706: the page size crosses 760 px */
        if (g.size && g.size !== size) paintIdeas(g.name, g.list);
      });
      drawLines();
    });
  }
  /* ---- add to queue / ask to close (SPEC-0637) ---- */
  /* the nodes of an action area, for a row and for an idea (SPEC-0717), the message first */
  function actKit(busy, msg) {
    var nodes = [];
    function add(node, key) { node.nwKey = key; nodes.push(node); return node; }
    /* focus can be put on these, also on the node a later paint makes in their place */
    function landing(node, key) { node.setAttribute("tabindex", "-1"); return add(node, key); }
    function act(text, cls, key, fn) {
      var b = button(text, cls, fn);
      b.nwKey = key;
      if (busy) b.setAttribute("aria-disabled", "true");
      return b;
    }
    function preview(res, confirm, cancel) {
      var box = landing(el("div", "road-preview"), "preview"), bar = el("div", "road-choices");
      [res.summary].concat(res.effects || []).forEach(function (line, i) {
        box.appendChild(el("p", i ? "" : "road-summary", line));
      });
      bar.appendChild(act("Confirm", "road-confirm", "confirm", confirm));
      bar.appendChild(act("Cancel", "road-cancel", "cancel", cancel));
      box.appendChild(bar);
    }
    if (msg) landing(el("p", "msg " + msg.cls, msg.text), "msg").setAttribute("role", "status");
    return { nodes: nodes, add: add, act: act, preview: preview };
  }
  /* an apply answer in words */
  function applyMsg(r, done) {
    if (r.status === 200) {
      return r.body.mail_error
        ? { cls: "warn", text: done + ". The mail reported an error: " + r.body.mail_error }
        : { cls: "ok", text: done };
    }
    return { cls: "err", text: refusalText(r) +
             (r.status === 0 || r.status >= 500 ? " It may have been applied: check the row." : "") };
  }
  /* Writes only what changed; an open preview is not rebuilt by a refresh. */
  function paintAct(e) {
    var a = e.action, pre = e.preview;
    var sig = JSON.stringify([pre ? pre.n : a, e.busy, e.msg]);
    if (sig === e.actSig) return;
    e.actSig = sig;
    var kit = actKit(e.busy, e.msg);
    if (pre) {
      kit.preview(pre.res, function () { applyRow(e); }, function () {
        if (e.busy) return;
        e.preview = null;
        repaintAct(e, "go");
      });
    } else if (a && a.requested_at) {
      kit.add(el("p", "", "Close requested " + String(a.requested_at).slice(0, 10) + " " +
                 clock(a.requested_at) + ", not answered yet"), "sent");
    } else if (a) {
      if (a.answer) kit.add(el("p", "road-answer", "Conductor answered: " + a.answer.text), "answer");
      kit.add(kit.act(a.kind === "add" ? "Add to queue" : "Ask the conductor to check and close",
                      "road-go", "go", function () { planRow(e); }), "go");
    }
    e.act.replaceChildren.apply(e.act, kit.nodes);
  }
  /* a paint the reader asked for: SPEC-0636's scroll correction, and the focus stays in the row
     or goes to `to` (the preview or the message) */
  function repaintAct(e, to) {
    var active = doc.activeElement;
    var held = active && e.act.contains(active) ? active.nwKey : null;
    var anchor = roadAnchor(null);
    var before = anchor && anchor.getBoundingClientRect().top;
    paintAct(e);
    paintFirst();
    if (anchor && env.scrollBy) {
      var after = anchor.getBoundingClientRect().top;
      if (after !== before) env.scrollBy(0, after - before);
    }
    var key = to || held, hit = key && rd.view && rd.view.selected === e && findKey(e.act, key);
    if (hit && doc.activeElement !== hit) hit.focus({ preventScroll: true });
  }
  async function planRow(e) {
    if (e.busy || !e.action) return;
    var gen = rd.gen, kind = e.action.kind;
    var path = "/api/roadmap/" + encodeURIComponent(e.id) + "/plan";
    e.busy = true;
    e.msg = null;
    repaintAct(e);
    var r = await post(path, { form: kind }, ROAD_READ_MS);
    if (badCsrf(r) && await refreshCsrf()) r = await post(path, { form: kind }, ROAD_READ_MS);
    e.busy = false;
    if (gen !== rd.gen) return;
    var to = null;
    if (r.status === 200 && r.body.plan_token) {
      if (e.action && e.action.kind === kind) {      /* else a refresh took the action away */
        e.preview = { kind: kind, res: r.body, n: ++planSeq };
        to = "preview";
      }
    } else {
      e.msg = { cls: "err", text: refusalText(r) };
      to = "msg";
    }
    repaintAct(e, to);
  }
  async function applyRow(e) {
    var pre = e.preview;
    if (e.busy || !pre) return;
    var gen = rd.gen;
    e.busy = true;
    e.msg = null;
    repaintAct(e);
    var r = await post("/api/roadmap/" + encodeURIComponent(e.id) + "/apply",
                       { form: pre.kind, plan_token: pre.res.plan_token }, ROAD_READ_MS);
    if (badCsrf(r)) await refreshCsrf();
    e.busy = false;
    if (gen !== rd.gen) return;
    e.preview = null;
    e.msg = applyMsg(r, pre.kind === "add" ? "Added to queue as " + r.body.campaign : "Request sent to the conductor");
    repaintAct(e, "msg");
    loadRoad("rev");
  }

  /* ---- SPEC-0717: Add to queue for one idea, wherever the page holds it ---- */
  /* one per idea for the life of the page; it knows nothing of the roadmap */
  var ideaControls = new Map();
  /* `onApplied(added, at)`: the last one passed wins; `onApplied.at()`, when given, is read as
     Confirm is activated and handed back with the answer */
  function ideaQueueControl(ideaId, onApplied) {
    var c = ideaControls.get(ideaId);
    if (!c) ideaControls.set(ideaId, c = ideaControl("/api/ideas/" + encodeURIComponent(ideaId), {}));
    c.applied = onApplied;
    return c;
  }
  /* ---- SPEC-0894: Undo, Close and Keep open of one idea ---- */
  var CARE_ACTS = { undo: "Undo", close: "Close", keep: "Keep open",
    "accept-project": "Accept project", "reject-project": "Reject project",     /* SPEC-0898 */
    "accept-epic": "Accept epic", "reject-epic": "Reject epic",
    "accept-duplicate": "Accept duplicate", "reject-duplicate": "Reject duplicate" };
  var careControls = new Map();
  function ideaCareControl(ideaId, onApplied) {
    var c = careControls.get(ideaId);
    if (!c) careControls.set(ideaId, c = careControl("/api/care/" + encodeURIComponent(ideaId)));
    c.applied = onApplied;
    return c;
  }
  function careControl(path) {
    var forms = [], done = null, busy = false, preview = null, msg = null, sig = null;
    var c = { node: el("div", "road-act"), applied: null };
    /* what was applied is not offered again while the list still says what it said then */
    function open() { return forms.join() === done ? [] : forms; }
    function paint(to) {
      var active = doc.activeElement, held = active && c.node.contains(active) ? active.nwKey : null;
      var next = JSON.stringify([preview ? preview.n : open(), busy, msg]);
      if (next !== sig) {
        sig = next;
        var kit = actKit(busy, msg);
        if (preview) kit.preview(preview.res, apply, cancel);
        else open().forEach(function (form) {
          kit.add(kit.act(CARE_ACTS[form], "care-go", "care-" + form, function () { plan(form); }), "care-" + form);
        });
        c.node.replaceChildren.apply(c.node, kit.nodes);
      }
      var key = to || held, hit = key && c.node.isConnected && findKey(c.node, key);
      if (hit && doc.activeElement !== hit) hit.focus({ preventScroll: true });
    }
    async function plan(form) {
      if (busy || open().indexOf(form) < 0) return;
      busy = true;
      msg = null;
      paint();
      var r = await post(path + "/plan", { form: form }, ROAD_READ_MS);
      if (badCsrf(r) && await refreshCsrf()) r = await post(path + "/plan", { form: form }, ROAD_READ_MS);
      busy = false;
      var to = null;
      if (forms.indexOf(form) >= 0) {             /* else the answer is discarded */
        if (r.status === 200 && r.body.plan_token) {
          preview = { res: r.body, n: ++planSeq, form: form };
          to = "preview";
        } else {
          msg = { cls: "err", text: refusalText(r) };
          to = "msg";
        }
      }
      paint(to);
    }
    function cancel() {
      if (busy) return;
      var form = preview.form;
      preview = null;
      paint("care-" + form);
    }
    async function apply() {
      var pre = preview;
      if (busy || !pre) return;
      busy = true;
      msg = null;
      paint();
      var r = await post(path + "/apply", { form: pre.form, plan_token: pre.res.plan_token }, ROAD_READ_MS);
      if (badCsrf(r)) await refreshCsrf();
      busy = false;
      preview = null;
      if (r.status === 200) done = forms.join();
      msg = applyMsg(r, r.body && r.body.summary);
      paint("msg");
      if (c.applied) c.applied();
    }
    c.offer = function (list) {
      forms = list;
      if (forms.join() !== done) done = null;
      if (preview && !busy && forms.indexOf(preview.form) < 0) preview = null;
      paint();
    };
    c.shows = function () { return !!preview || busy || !!msg; };
    return c;
  }

  /* `fields`: what a plan posts, and an apply beside its token (SPEC-0870) */
  function ideaControl(path, fields) {
    var offered = false, added = false, busy = false, preview = null, msg = null, sig = null;
    var c = { node: el("div", "road-act"), applied: null, painted: null };
    /* the page's repaint finds the same element again in here */
    function own(n) {
      if (n.nodeType !== 1) return;
      n.nwControl = c.node;
      Array.from(n.children).forEach(own);
    }
    /* writes only what changed; `to`, or the element that had the focus, is focused */
    function paint(to) {
      var active = doc.activeElement, held = active && c.node.contains(active) ? active.nwKey : null;
      var go = !added && (offered || busy);
      var next = JSON.stringify([preview ? preview.n : go, busy, msg]);
      if (next !== sig) {
        sig = next;
        var kit = actKit(busy, msg);
        if (preview) kit.preview(preview.res, apply, cancel);
        else if (go) kit.add(kit.act("Add to queue", "road-go", "go", plan), "go");
        kit.nodes.forEach(own);
        c.node.replaceChildren.apply(c.node, kit.nodes);
      }
      var key = to || held, hit = key && c.node.isConnected && findKey(c.node, key);
      if (hit && doc.activeElement !== hit) hit.focus({ preventScroll: true });
      if (c.painted) c.painted();                /* SPEC-0724: the roadmap's first line */
      if (c.changed) c.changed(busy);            /* SPEC-0870: the home page's row */
    }
    async function plan() {
      if (busy || !offered || added) return;
      busy = true;
      msg = null;
      paint();
      var r = await post(path + "/plan", fields, ROAD_READ_MS);
      if (badCsrf(r) && await refreshCsrf()) r = await post(path + "/plan", fields, ROAD_READ_MS);
      busy = false;
      var to = null;
      if (offered) {                             /* else the answer is discarded */
        if (r.status === 200 && r.body.plan_token) {
          preview = { res: r.body, n: ++planSeq };
          to = "preview";
        } else {
          msg = { cls: "err", text: refusalText(r) };
          to = "msg";
        }
      }
      paint(to);
    }
    function cancel() {
      if (busy) return;
      preview = null;
      paint("go");
    }
    async function apply() {
      var pre = preview;
      if (busy || !pre) return;
      var at = c.applied && c.applied.at ? c.applied.at() : null;
      busy = true;
      msg = null;
      paint();
      var r = await post(path + "/apply", Object.assign({ plan_token: pre.res.plan_token }, fields), ROAD_READ_MS);
      if (badCsrf(r)) await refreshCsrf();
      busy = false;
      preview = null;
      added = r.status === 200;
      msg = applyMsg(r, "Added to queue as " + r.body.campaign);
      paint("msg");
      if (c.applied) c.applied(added, at);
    }
    c.offer = function (on) {
      offered = !!on;
      if (!offered && !busy) preview = null;
      paint();
    };
    c.shows = function () { return !!preview || busy || !!msg || (offered && !added); };
    c.preview = function () { return preview; };
    c.start = function () {                       /* SPEC-0870: offered, and the preview begun */
      offered = true;
      added = false;
      if (preview) return paint();
      plan();
    };
    return c;
  }

  /* ---- SPEC-0870: the writes of a suggested work row ---- */

  var suggestControls = new Map();
  function workControl(entry, onApplied, onBusy) {
    if (entry.kind === "idea") {
      var own = ideaQueueControl(entry.idea_id, onApplied);
      own.changed = onBusy;
      return own;
    }
    var c = suggestControls.get(entry.key);
    if (!c) {
      c = ideaControl("/api/suggest/" + encodeURIComponent(entry.key), { form: "add" });
      suggestControls.set(entry.key, c);
    }
    c.applied = onApplied;
    c.changed = onBusy;
    return c;
  }
  /* `step` is "plan", "apply" (with the plan's token) or "both", one click */
  async function workAction(key, step, form, token) {
    var path = "/api/suggest/" + encodeURIComponent(key);
    async function once() {
      if (step === "apply") return post(path + "/apply", { form: form, plan_token: token }, ROAD_READ_MS);
      var r = await post(path + "/plan", { form: form }, ROAD_READ_MS);
      if (step === "plan" || r.status !== 200) return r;
      return post(path + "/apply", { form: form, plan_token: r.body.plan_token }, ROAD_READ_MS);
    }
    var r = await once();
    if (badCsrf(r) && await refreshCsrf()) r = await once();
    return r.status === 200 ? { ok: true, body: r.body }
      : { ok: false, error: r.body.error || refusalText(r) };
  }
  /* ---- the campaign drilldown (SPEC-0430) ---- */


  /* ---- the flow across campaigns (SPEC-0614) ---- */

  var AGG_KEYS = ["project", "since", "until"];
  /* filters: null while the view is closed; "" is no bound */
  var ag = { filters: null, gen: 0, doc: null, node: null, bar: null, projects: [] };
  function routeFilters() {
    var m = /^#\/flow(?:\/([^&]*))?$/.exec(String(env.location.hash || ""));
    if (!m) return null;
    var parts = (m[1] || "").split("/"), out = {};
    AGG_KEYS.forEach(function (key, i) {
      try { out[key] = decodeURIComponent(parts[i] || ""); } catch (e) { out[key] = ""; }
    });
    return out;
  }
  function routeAgg() {
    var filters = routeFilters();
    if (JSON.stringify(filters) === JSON.stringify(ag.filters)) return;
    ag.filters = filters;
    ag.gen += 1;                                  /* a response for the old filters is dropped */
    ag.doc = null;
    if (filters === null) return;
    ["agg-msg", "agg-summary", "agg-graph", "agg-node", "agg-other"].forEach(function (id) { put(id, []); });
    ag.scroll = null;
    renderAggBar();
    loadAgg();
  }
  function aggHash() {
    var parts = AGG_KEYS.map(function (key) { return encodeURIComponent(ag.bar[key].value || ""); });
    var tail = parts.join("/").replace(/\/+$/, "");
    env.location.hash = "#/flow" + (tail ? "/" + tail : "");
  }
  /* built once, so a filter change never takes the focus from the control being edited */
  function renderAggBar() {
    if (!ag.bar) {
      ag.bar = { project: el("select", "agg-project"), since: el("input", "agg-since"),
                 until: el("input", "agg-until"), names: null };
      var nodes = [["project", "Project"], ["since", "From"], ["until", "To"]].map(function (pair) {
        var control = ag.bar[pair[0]], label = el("label", "", pair[1]);
        if (pair[0] !== "project") control.setAttribute("type", "date");
        control.setAttribute("aria-label", pair[1]);
        control.addEventListener("change", aggHash);
        label.appendChild(control);
        return label;
      });
      var refresh = el("button", "agg-refresh", "Refresh");
      refresh.setAttribute("type", "button");
      refresh.addEventListener("click", function () { loadAgg(); });
      put("agg-bar", nodes.concat([refresh]));
    }
    var names = ag.projects.slice(), chosen = ag.filters.project;
    if (chosen && names.indexOf(chosen) < 0) names.push(chosen);
    if (JSON.stringify(names) !== ag.bar.names) {
      ag.bar.names = JSON.stringify(names);
      ag.bar.project.replaceChildren.apply(ag.bar.project, [""].concat(names).map(function (name) {
        var option = el("option", "", name || "All projects");
        option.value = name;
        return option;
      }));
    }
    AGG_KEYS.forEach(function (key) {
      if (ag.bar[key].value !== ag.filters[key]) ag.bar[key].value = ag.filters[key];
    });
  }
  async function loadAgg() {
    if (ag.filters === null) return;
    ag.gen += 1;
    var gen = ag.gen, res, body = null;
    var path = "/api/flow/aggregate?" + AGG_KEYS.map(function (key) {
      return key + "=" + encodeURIComponent(ag.filters[key]);
    }).join("&");
    put("agg-msg", [el("p", "muted", "loading")]);
    try {
      var r = await bounded(path, { cache: "no-store", credentials: "same-origin" }, AGG_MS, readJson);
      res = r.res; body = r.val;
    } catch (e) { res = { status: 0 }; }
    if (gen !== ag.gen) return;
    if (res.status !== 200 || !body || !body.sample) {
      put("agg-msg", [el("p", "msg err", "Can't load the flow (" + (res.status || "unreachable") +
                                         (body && body.error ? ": " + body.error : "") + ").")]);
      return;
    }
    put("agg-msg", []);
    ag.doc = body;
    ag.projects = body.projects || [];
    renderAggBar();
    drawAgg();
  }
  function edgeWeights(d) {
    var counts = d.definition.edges.map(function (e) { return d.edges[e.id] || 0; });
    var max = Math.max.apply(Math, counts), out = {};
    d.definition.edges.forEach(function (e, i) {
      if (counts[i]) out[e.id] = Math.ceil(4 * counts[i] / max);
    });
    return out;
  }
  function aggSelect(id) {
    ag.node = ag.node === id ? null : id;
    drawAgg();
  }
  function aggSummary(d) {
    var s = d.sample, span = d.span || {};
    var parts = [s.campaigns + (s.campaigns === 1 ? " campaign: " : " campaigns: ") + s.merged +
                 " merged, " + s.handed_off + " handed off, " + s.abandoned + " abandoned, " +
                 s.live + " live"];
    if (s.unreadable) parts.push(s.unreadable + " unreadable");
    if (s.with_gaps) parts.push(s.with_gaps + " with gaps");
    if (span.first) parts.push(String(span.first).slice(0, 10) + " to " + String(span.last).slice(0, 10));
    var known = function (v) { return v === null || v === undefined ? "none" : v; };
    return [el("p", "agg-sample", parts.join(" \u00b7 ")),
            el("p", "agg-loops", "loops: " + d.loops.total + " total, median " +
                                 known(d.loops.median) + ", max " + known(d.loops.max)),
            el("p", "muted", d.caption)];
  }
  /* one node's figures, each with how many of the sampled campaigns recorded it */
  function aggFigures(label, row, size) {
    var of = function (n) { return ", recorded in " + n + " of " + size + " campaigns"; };
    var out = [el("h3", "", label),
               el("p", "", row.visits + " visits \u00b7 " + row.runs + " runs \u00b7 in " +
                           row.campaigns + " of " + size + " campaigns")];
    out.push(el("p", "agg-time", num(row.time_s) === null ? "time not recorded" :
                "time " + flowLib.duration(row.time_s) + (row.time_basis === "agent" ? " agent" : "") +
                of(row.time_campaigns)));
    out.push(el("p", "agg-cost", num(row.cost_usd) === null ? "cost not recorded" :
                "cost " + formatUsd(row.cost_usd) + of(row.cost_campaigns)));
    if (row.cost_unrecorded_runs) {
      out.push(el("p", "muted", row.cost_unrecorded_runs + " runs without a recorded cost"));
    }
    return out;
  }
  function aggNode(d) {
    var node = d.definition.nodes.filter(function (n) { return n.id === ag.node; })[0];
    if (!node) return [el("p", "muted", "Select a node for its time and cost.")];
    var size = d.sample.campaigns;
    var out = aggFigures(node.label, d.nodes[node.id], size);
    (d.definition.groups || []).forEach(function (g) {      /* a frame has no box of its own */
      if (g.members.indexOf(node.id) >= 0) out = out.concat(aggFigures(g.label + " (all)", d.nodes[g.id], size));
    });
    return out;
  }
  function aggOther(d) {
    var out = [el("h3", "", "Other transitions")];
    if (!d.other.length) out.push(el("p", "muted", "none"));
    d.other.forEach(function (t) {
      out.push(el("p", "flow-other", t.from + " \u2192 " + t.to + " \u00d7" + t.count +
                                     " in " + t.campaigns + " campaigns"));
    });
    var u = d.unplaced;
    if (u && u.runs) {
      out.push(el("p", "", "Unplaced runs: " + u.runs + " \u00b7 cost " +
                  (num(u.cost_usd) === null ? "not recorded" : formatUsd(u.cost_usd))));
    }
    return out;
  }
  function drawAgg() {
    var d = ag.doc;
    if (!d) return;
    var active = doc.activeElement;
    var focused = active && active.getAttribute ? active.getAttribute("data-node") : null;
    var nodes = {};
    put("agg-summary", aggSummary(d));
    var left = ag.scroll ? ag.scroll.scrollLeft || 0 : 0;
    ag.scroll = flowScroll(flowLib.renderFlow(doc, d.definition, d, d.caption,
                                              { view: "full", selected: ag.node, onSelect: aggSelect,
                                                nodes: nodes, edgeWeights: edgeWeights(d) }));
    put("agg-graph", [ag.scroll]);
    put("agg-node", aggNode(d));
    put("agg-other", aggOther(d));
    if (focused && nodes[focused]) nodes[focused].focus({ preventScroll: true });
    ag.scroll.scrollLeft = left;
  }

  var dv = { folds: {}, act: newAct(), park: null, cardSig: null, cid: null, doc: null, gen: 0, loading: null, open: {}, raw: false, sel: null, round: null, identSig: null, runSig: null, notesSig: null,
             stack: [], listTop: 0,                    /* SPEC-0658: what is open in the pane, the top last */
             timer: null, updated: null,               /* SPEC-0617 */
             tail: { ctrl: null, run: null, lines: [], ended: false, gen: 0, retry: null, note: "" } };

  function routeCid() {
    var m = /^#\/c\/([^&]+)$/.exec(String(env.location.hash || ""));
    if (!m) return null;
    try { return decodeURIComponent(m[1]); } catch (e) { return null; }
  }

  /* SPEC-0848: `#/q/<ESC-id>` (a tapped notification) opens that question's preview */
  var wantQuestion = null;
  function routeQuestion() {
    var m = /^#\/q\/([^&\/]+)$/.exec(String(env.location.hash || ""));
    wantQuestion = null;
    if (!m) return;
    try { wantQuestion = decodeURIComponent(m[1]); } catch (e) { return; }
    openQuestion();
  }
  /* Waits for a snapshot. An old one (`marked`) that lacks the question may only be behind: the
     next one decides. The fragment is dropped, so a reload does not reopen it. */
  function openQuestion() {
    if (wantQuestion === null || !home.view()) return;
    var key = "esc:" + wantQuestion;
    if (marked() && homeLib.previewModel(key, home.view()).gone) return;
    wantQuestion = null;
    env.history.replaceState(null, "", env.location.pathname + env.location.search);
    home.open(key, true, true);
  }

  function showViews(cid, onIdeas, onSystem) {
    var here = !cid && !rd.open && ag.filters === null && !onIdeas && !onSystem;
    var covers = !!story && story.route(env.location.hash);      /* SPEC-0973 */
    if (doc.body) doc.body.classList.toggle("home", here);       /* the story page keeps its panel */
    if (doc.body) doc.body.classList.toggle("is-story", covers);
    if (!here || covers !== onStory) home.close(false);
    var left = onStory && !covers;
    onStory = covers;
    if (left) home.redraw();                      /* it was measured while hidden */
    var main = $("main"), drill = $("drill"), road = $("road"), agg = $("agg");
    if (main) main.classList.toggle("hidden", !!cid || rd.open || ag.filters !== null || onIdeas || onSystem);
    var link = $("ideas-link");                                   /* SPEC-0780 */
    if (link) { if (onIdeas) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current"); }
    var sys = $("system-link");                                   /* SPEC-0903 */
    if (sys) { if (onSystem) sys.setAttribute("aria-current", "page"); else sys.removeAttribute("aria-current"); }
    if (agg) agg.classList.toggle("hidden", ag.filters === null);
    if (drill) drill.classList.toggle("hidden", !cid);
    if (road) road.classList.toggle("hidden", !rd.open);
    if (doc.body) doc.body.classList.toggle("is-run", !!cid);      /* SPEC-0662: the one-screen grid */
    if (story) story.main(here && !covers);                         /* SPEC-0975: the line */
  }
  function route() {
    routeRoad();
    routeAgg();
    var cid = routeCid();
    var onIdeas = ideas.route(env.location.hash);      /* SPEC-0780: before the run page's title */
    var onSystem = system.route(env.location.hash);    /* after `ideas`: it keeps its own title */
    showViews(cid, onIdeas, onSystem);
    if (cid !== dv.cid) turnDrill(cid, onIdeas || onSystem);
    routeQuestion();                                  /* once the home page is the one shown */
  }

  function turnDrill(cid, onIdeas) {
    if (!onIdeas) doc.title = cid ? cid + " \u00b7 nightwright" : "nightwright";     /* SPEC-0692 */
    closeTail();
    dv.cid = cid;
    dv.doc = null;
    dv.open = {};
    dv.raw = false;
    dv.sel = dv.round = dv.identSig = dv.runSig = dv.notesSig = null;
    dv.stack = [];
    dv.hl = dv.chartSig = dv.paneSig = dv.shownPark = null;
    dv.chart = false;
    dv.listTop = 0;
    dv.folds = {};                  /* SPEC-0657: the opened items' folds */
    hideTip();
    resetTail();
    if ($("drill-draw")) $("drill-draw").scrollLeft = 0;
    clearDrillTimer();
    dv.updated = null;
    if ($("drill-updated")) setText("drill-updated", "");
    dv.gen += 1;
    dv.act = newAct();
    dv.park = null;
    dv.cardSig = null;
    if (cid) {
      put("drill-ident", [el("strong", "ident-label", cid)]);
      ["drill-state", "drill-rounds", "drill-notes", "drill-draw", "drill-chart", "drill-pane"].forEach(function (id) { if ($(id)) put(id, []); });
      loadDrill();
    }
  }

  /* SPEC-0617: a quiet snapshot says nothing about a long run, so an open drilldown also reloads
     DRILL_MS after each load ends. A one-shot chain: no tick can overlap a load. */
  function clearDrillTimer() {
    if (dv.timer !== null) { env.clearTimeout(dv.timer); dv.timer = null; }
  }
  function armDrill(status) {
    clearDrillTimer();
    var s = dv.doc && dv.doc.state;
    if (!dv.cid || hidden() || DRILL_REFUSED.indexOf(status) >= 0 || (s && DRILL_FINAL.indexOf(s.state) >= 0)) return;
    dv.timer = env.setTimeout(function () { dv.timer = null; loadDrill(); }, DRILL_MS);
  }

  async function loadDrill() {
    if (!dv.cid || hidden()) return;
    if (dv.loading) return dv.loading;
    clearDrillTimer();
    var gen = dv.gen, cid = dv.cid, status = 0;
    dv.loading = (async function () {
      var res, body = null;
      try {
        var r = await bounded("/api/campaigns/" + encodeURIComponent(cid), { cache: "no-store", credentials: "same-origin" },
                              READ_MS, readJson);      /* SPEC-0434: never a hung drilldown */
        res = r.res; body = r.val;
      } catch (e) { res = { status: 0 }; }
      if (gen !== dv.gen) return;
      status = res.status;
      if (res.status !== 200 || !body) {
        /* what is shown stays, marked as stale; a refusal is shown in its place */
        if (dv.doc && DRILL_REFUSED.indexOf(res.status) < 0) {
          setText("drill-updated", "updated " + dv.updated + " · last reload failed (" + res.status + ")");
        } else {
          put("drill-state", [el("p", "msg err", res.status === 404 ? "No such campaign." : "Can't load the campaign (" + res.status + ").")]);
        }
        return;
      }
      dv.doc = body;
      renderDrill();
      dv.updated = clockS(serverNow());
      setText("drill-updated", "");
      var run = body.current_run;
      if (run && (run !== dv.tail.run || (!dv.tail.ctrl && !dv.tail.ended && dv.tail.retry === null))) openTail(run);
    })().finally(function () {
      dv.loading = null;
      if (gen !== dv.gen) loadDrill();       /* the campaign changed meanwhile: load it now */
      else armDrill(status);
    });
    return dv.loading;
  }

  function section(v, fn) {
    if (isErr(v)) return [el("p", "muted", v.error)];
    return fn(v);
  }

  /* SPEC-0692: the tab names the item, once its document says what it is */
  function tabTitle(s) {
    if (!s || isErr(s) || !s.identity) return;
    var name = namesLib.workName(s.identity, presentName(s.identity, s.label, s.spec_id, dv.cid));
    doc.title = [name, namesLib.has(s.identity.project) ? s.identity.project : "no project", "nightwright"]
      .join(" \u00b7 ");
  }

  function renderDrill() {
    var d = dv.doc;
    var s0 = d.state;
    tabTitle(s0);
    var h = parkedNow(d);
    if (h && dv.park !== h.parked_at) {       /* another park: what was typed or said is about the last one */
      dv.park = h.parked_at;
      dv.act = newAct();
    }
    var park = !isErr(s0) && s0 && s0.park;   /* a new park shows its card again */
    var seen = park ? (h ? h.parked_at : JSON.stringify(park)) : null;
    if (seen !== dv.shownPark) { dv.shownPark = seen; dv.chart = false; }
    if (h) renderHandover(d, h);
    else dv.cardSig = null;
    if (!h) putKeepingFocus("drill-state", section(s0, function (s1) {
      var n = [];
      if (dv.act.done) n.unshift(keyed("act-msg", el("p", "msg ok", dv.act.done)));
      if (s1.park) n.push(parkBlock(d, s1.park));
      if (d.judgement && !isErr(d.judgement)) n.push(judgeBlock(d.judgement));
      if (d.applied_judgements && !isErr(d.applied_judgements)) n.push(appliedBlock(d.applied_judgements));
      return n;
    }));
    renderSwap();
    renderRun();
    renderChart();
    renderPane();
  }

  /* SPEC-0625: a <details> that a redraw leaves as the reader had it (dv.open, per campaign) */
  function remembered(key, cls, label, kids) {
    var d = el("details", cls);
    d.open = !!dv.open[key];
    d.addEventListener("toggle", function () { dv.open[key] = !!d.open; });
    d.appendChild(keyed(key, el("summary", "", label)));
    kids.forEach(function (k) { d.appendChild(k); });
    return d;
  }

  function findingRow(g) {
    var item = el("div", "finding" + (g.status === "fixed" || g.status === "waived" ? " is-resolved" : ""));
    var head = el("div", "finding-head");
    var high = ["blocker", "critical", "major", "must_fix"].indexOf(g.severity) >= 0;
    var loops = g.loops || [];
    [el("span", "sev " + (high ? "sev-high" : "sev-low"), g.severity || "unrated"),
     el("span", "finding-title", g.title),
     el("span", "finding-loops", "seen in " + (loops.length === 1 ? "loop " : "loops ") + loops.join(",")),
     g.status ? el("span", "finding-status", g.status) : null,
     el("span", "muted", personasText(g.personas))].forEach(function (n) { if (n) head.appendChild(n); });
    item.appendChild(head);
    item.appendChild(remembered("park:" + g.key, "finding-more", "details",
      [el("div", "park-text", g.detail), el("div", "park-text muted", (g.files || []).join("\n"))]));
    return item;
  }

  /* SPEC-0710: the park judge's latest judgement; a suggestion, nothing is applied */
  function judgeBlock(j) {
    var box = el("div", "park-word");
    var said = j.choice ? (j.status === "suggested" ? ": suggests " : ": answered ") + j.choice : "";
    box.appendChild(el("p", "muted", "Park judge (" + j.status + ")" + said));
    if (j.note) box.appendChild(el("p", "muted", j.note));
    if (j.reason) box.appendChild(el("p", "park-text", j.reason));
    if ((j.problems || []).length) box.appendChild(el("p", "park-text", "Problems: " + j.problems.join(", ")));
    (j.acs || []).forEach(function (a) {
      var text = [a.how_to_check, a.why_not_before_merge].filter(Boolean).join("; ");
      box.appendChild(el("p", "park-text", a.ac + (text ? ": " + text : "")));
    });
    if (j.escalation_id) box.appendChild(el("p", "park-text", "Escalation " + j.escalation_id));
    else if (j.escalation_error) box.appendChild(el("p", "park-text", "Escalation not filed: " + j.escalation_error));
    return box;
  }

  /* SPEC-0728: every applied judgement, with its reason and how to take it back */
  function appliedBlock(rows) {
    var box = el("div", "park-word");
    box.appendChild(el("p", "muted", "Applied judgements"));
    rows.forEach(function (r) {
      var acs = (r.acs || []).length ? " \u2014 " + r.acs.join(", ") : "";
      box.appendChild(el("p", "park-text", r.choice + " by " + r.by + " at " + r.at + ": " + r.status + acs));
      box.appendChild(el("p", "park-text", "judge's reason: " + r.reason));
      if (r.assertion) box.appendChild(el("p", "park-text", r.assertion));
      box.appendChild(el("p", "park-text muted", "undo: " + r.undo));
    });
    return box;
  }

  /* ---- a parked campaign's card and actions (SPEC-0629) ---- */

  function newAct() {
    return { open: null, mode: "continue", note: "", cap: "", keep: false, text: "",
             busy: false, msg: null, confirm: null, done: null };
  }

  function parkedNow(d) {
    var h = d.handover;
    return h && !isErr(h) && d.state && !isErr(d.state) && d.state.park ? h : null;
  }

  function showCard(id, on) {
    if ($(id)) $(id).classList[on ? "remove" : "add"]("hidden");
  }

  /* rebuilt only when what it shows changed: a reload must not disturb what is being typed */
  function renderHandover(d, h) {
    var a = dv.act, s = d.state;
    var age = h.parked_at ? Math.max(0, (serverNow() - Date.parse(h.parked_at)) / 1000) : null;
    var ageText = age === null ? "" : age >= 172800 ? Math.floor(age / 86400) + " days" : formatAge(age);
    /* with a form open, a ticking age is no reason to rebuild it */
    var sig = JSON.stringify([h, s, a.open ? "" : ageText, d.flow_medians, a.open, a.busy, a.msg, a.confirm, d.judgement, d.applied_judgements]);
    if (sig === dv.cardSig) return;
    dv.cardSig = sig;
    var n = [el("p", "park-cause", parkCause(s.park, h))];       /* the identity line has the title and cost */
    n.push(el("p", "park-move" + (h.waits_on === "you" ? " is-you" : ""), moveText(h, ageText)));
    if (h.waits_for_text) n.push(el("p", "muted", "Waits for " + h.waits_for_text));
    if (h.hold) n.push(el("p", "park-hold", h.hold));
    if (h.word) n.push(quote("The steward's last word", "word", h.word.text));
    else if (h.decision) n.push(quote("The conductor's last note", "word", h.decision.text));
    var scored = h.rounds.filter(function (r) { return num(r.score) !== null && num(r.pass_score) !== null; });
    if (scored.length) n.push(scoreStrip(scored));
    var side = [actionArea(s, h)];
    if (num(h.estimated_usd) > 0) side.push(el("p", "muted", "Runs with no recorded cost add an estimated " + formatUsd(h.estimated_usd) + "."));
    if (s.park.detail) n.push(remembered("park-text", "park-full", "Full park text", [el("div", "park-text", s.park.detail)]));
    if (d.judgement && !isErr(d.judgement)) n.push(judgeBlock(d.judgement));
    if (d.applied_judgements && !isErr(d.applied_judgements)) n.push(appliedBlock(d.applied_judgements));
    var card = el("div", "handover"), left = el("div", "handover-main"), right = el("div", "handover-side");
    n.forEach(function (x) { left.appendChild(x); });
    side.forEach(function (x) { right.appendChild(x); });
    card.appendChild(left);
    card.appendChild(right);
    putKeepingFocus("drill-state", [card]);
  }

  function moveText(h, ageText) {
    var since = ageText ? " for " + ageText : "";
    if (h.waits_on === "queue") {
      var left = h.resume_at ? (Date.parse(h.resume_at) - serverNow()) / 1000 : 0;
      return "Parked" + since + ". The queue resumes it by itself" + (left > 0 ? " in about " + formatAge(left) : " soon") + ", so you can leave it.";
    }
    if (h.question) return "Waiting on you" + since + ". It asks: " + h.question.text.split("\n")[0] + " Answer " + h.question.id + " under Needs you on the home page.";
    if (h.owner === "human") return "Waiting on you" + since + ".";
    if (h.waits_on === "steward") return "Parked" + since + ". It is with the project's steward, and you can still act here.";
    return "Parked" + since + ". It is with the conductor, and you can still act here.";
  }

  function quote(who, key, text) {
    var box = el("div", "park-word");
    box.appendChild(el("p", "muted", who));
    text = String(text || "");
    if (text.length <= 260) { box.appendChild(el("p", "park-text", text)); return box; }
    var cut = text.lastIndexOf(" ", 240);
    box.appendChild(el("p", "park-text", text.slice(0, cut > 0 ? cut : 240) + "\u2026"));
    box.appendChild(remembered("park-" + key, "", "Read all of it", [el("p", "park-text", text)]));
    return box;
  }

  function scoreStrip(rounds) {
    var fig = el("figure", "scores"), plot = el("div", "scores-plot"), list = el("ol", "scores-cols");
    var line = el("div", "scores-pass"), pass = rounds[rounds.length - 1].pass_score;
    line.style.top = "calc(var(--plot) * " + (1 - Math.min(100, Math.max(0, pass)) / 100) + ")";       /* CSSOM: the CSP allows no attribute */
    line.setAttribute("aria-hidden", "true");
    plot.appendChild(line);
    rounds.forEach(function (r) {
      var li = el("li", "scores-col" + (r.score >= r.pass_score ? " is-pass" : ""));
      var track = el("div", "scores-track"), bar = el("div", "scores-bar");
      track.setAttribute("aria-hidden", "true");
      bar.style.height = Math.min(100, Math.max(0, r.score)) + "%";
      track.appendChild(bar);
      li.appendChild(track);
      li.appendChild(el("span", "scores-score", r.score));
      var block = el("span", "scores-block", blockingOf(r));
      block.appendChild(el("span", "scores-word", " blocking"));
      li.appendChild(block);
      list.appendChild(li);
    });
    fig.appendChild(el("figcaption", "", "Review scores, oldest first. " + roundsCaption(rounds)));
    plot.appendChild(list);
    fig.appendChild(plot);
    return fig;
  }

  function redrawAct() { if (dv.doc && parkedNow(dv.doc)) renderHandover(dv.doc, parkedNow(dv.doc)); }

  function openAct(name) {
    var a = dv.act;
    if (a.busy) return;
    a.open = a.open === name ? null : name;
    a.msg = a.confirm = null;
    redrawAct();
  }

  function modeText(mode, s, h) {
    var step = String(h.resume_to).replace(/_/g, " ").toLowerCase();
    var spent = h.loop_max && h.loops >= h.loop_max;
    if (mode === "review") return ["Review again", "Runs the reviewers on the code as it is, with no new fixes first."];
    if (mode === "fresh") return ["Start the loops over", "Sets the loop count back to 0" + (h.loop_max ? ", so it can use all " + h.loop_max + " again." : ".")];
    return s.park.reason === "loop_exhausted" && spent && h.resume_to === "IMPLEMENTING"
      ? ["One more try", "Has the implementer fix what it parked on. It usually parks again if the gates or review still fail."]
      : ["Continue", "Picks up at " + step + ", where it stopped."];
  }

  function actionArea(s, h) {
    var a = dv.act, box = el("div", "acts");
    var bar = el("div", "acts-bar");
    [["resume", "Resume"], ["ask", "Ask the conductor"], ["abandon", "Abandon"]].forEach(function (x) {
      var b = button(x[1], "act act-" + x[0], function () { openAct(x[0]); });
      b.setAttribute("aria-expanded", String(a.open === x[0]));
      if (a.busy) b.setAttribute("aria-disabled", "true");
      bar.appendChild(keyed("act-" + x[0], b));
    });
    box.appendChild(bar);
    if (a.msg) {
      var m = el("p", "msg " + a.msg.cls, a.msg.text);
      m.setAttribute("role", "status");
      box.appendChild(keyed("act-msg", m));
    }
    if (!a.open) return box;
    var form = el("div", "act-form");
    if (a.confirm) form.appendChild(confirmAct());
    else if (a.open === "resume") resumeForm(form, s, h);
    else if (a.open === "abandon") {
      form.appendChild(el("p", "", "Ends this campaign for good. Its branch is kept."));
      var keep = check("Keep the worktree on disk", a.keep, function (on) { a.keep = on; });
      keyed("keep", keep.children[0]);
      form.appendChild(keep);
      identLine(form);
      form.appendChild(submit("Preview", planAct));
    } else {
      form.appendChild(field("textarea", "Message to the conductor", a.text, function (v) { a.text = v; }));
      form.appendChild(submit("Send", applyAct));
    }
    box.appendChild(form);
    return box;
  }

  /* SPEC-0692: which item the form acts on */
  function identLine(form) {
    var s = dv.doc && dv.doc.state;
    if (!s || !s.identity) return;
    var line = el("div", "ident-line");
    named(s.identity, dv.doc.project_slots, presentName(s.identity, s.label, s.spec_id, dv.cid), "b", true)
      .forEach(function (n) { line.appendChild(n); });
    form.appendChild(line);
  }

  /* busy is said, not `disabled`: a disabled button would drop the keyboard focus */
  function submit(label, fn) {
    var b = button(dv.act.busy ? "Working\u2026" : label, "act-go", fn);
    if (dv.act.busy) b.setAttribute("aria-disabled", "true");
    return keyed("act-go:" + label, b);
  }

  /* after an answer the reader is taken to it: the preview, or the message */
  function focusAct(key) {
    var hit = findKey($("drill-state"), key);
    if (!hit) return;
    hit.setAttribute("tabindex", "-1");
    hit.focus({ preventScroll: true });
  }

  function resumeForm(form, s, h) {
    var a = dv.act, set = el("fieldset", "modes");
    set.appendChild(el("legend", "", "How should it continue?"));
    h.modes.forEach(function (mode) {
      var t = modeText(mode, s, h), lab = el("label", "mode"), radio = el("input", ""), words = el("span", "");
      radio.setAttribute("type", "radio");
      radio.setAttribute("name", "resume-mode");
      radio.checked = a.mode === mode;
      keyed("mode:" + mode, radio);
      radio.addEventListener("change", function () { a.mode = mode; });
      lab.appendChild(radio);
      words.appendChild(el("span", "mode-name", t[0]));
      words.appendChild(el("span", "muted", t[1]));
      lab.appendChild(words);
      set.appendChild(lab);
    });
    form.appendChild(set);
    form.appendChild(field("textarea", "Note for the implementer (optional)", a.note, function (v) { a.note = v; }));
    var cap = num(s.cap_usd);
    var f = field("input", "New cost cap in USD (optional" + (cap === null ? ")" : ", now " + formatUsd(cap) + ")"), a.cap, function (v) { a.cap = v; });
    f.children[1].setAttribute("inputmode", "decimal");
    form.appendChild(f);
    identLine(form);
    form.appendChild(submit("Preview", planAct));
  }

  function confirmAct() {
    var a = dv.act, c = a.confirm, box = keyed("act-confirm", el("div", "confirm"));
    box.appendChild(el("p", "summary", c.res.summary + "?"));
    (c.res.effects || []).forEach(function (t) { box.appendChild(el("p", "effect", t)); });
    var go = submit(c.body.form === "abandon" ? "Abandon" : "Resume", applyAct);
    go.classList.add(c.body.form === "abandon" ? "danger" : "primary");
    var bar = el("div", "acts-bar");
    bar.appendChild(go);
    bar.appendChild(keyed("act-back", button("Back", "act", function () { a.confirm = null; redrawAct(); })));
    box.appendChild(bar);
    return box;
  }

  function actBody() {
    var a = dv.act;
    if (a.open === "abandon") return { form: "abandon", keep_worktree: a.keep };
    if (a.open === "ask") return { form: "ask", text: a.text };
    var b = { form: "resume", mode: a.mode };
    if (a.note.trim()) b.note = a.note;
    if (a.cap.trim()) b.raise_cap = Number(a.cap);
    return b;
  }

  /* one request for the open action; the reply is dropped when the reader left the campaign */
  async function sendAct(step, body) {
    var a = dv.act, path = "/api/campaigns/" + encodeURIComponent(dv.cid) + "/" + step;
    a.busy = true; a.msg = null;
    redrawAct();
    var r = await post(path, body);
    /* a refused CSRF value means nothing was written, so sending again is safe */
    if (badCsrf(r) && await refreshCsrf()) r = await post(path, body);
    a.busy = false;
    return a === dv.act ? r : null;
  }

  async function planAct() {
    var a = dv.act, body = actBody();
    if (a.busy) return;
    if (body.raise_cap !== undefined && !(body.raise_cap > 0 && isFinite(body.raise_cap))) {
      a.msg = { cls: "err", text: "Write the cost cap as a number, such as 20." };
      return redrawAct();
    }
    var r = await sendAct("plan", body);
    if (!r) return;
    if (r.status === 200 && r.body.plan_token) a.confirm = { body: body, res: r.body };
    else actFailed(r);
    redrawAct();
    focusAct(a.confirm ? "act-confirm" : "act-msg");
  }

  async function applyAct() {
    var a = dv.act;
    if (a.busy) return;
    var body = a.confirm ? {} : actBody();
    if (a.confirm) {
      Object.keys(a.confirm.body).forEach(function (k) { body[k] = a.confirm.body[k]; });
      body.plan_token = a.confirm.res.plan_token;
    } else if (!body.text.trim()) {
      a.msg = { cls: "err", text: "Write a message first." };
      return redrawAct();
    }
    var r = await sendAct("apply", body);
    if (!r) return;
    a.confirm = null;
    if (r.status === 200) {
      a.open = null;
      a.text = body.form === "ask" ? "" : a.text;
      var said = r.body.summary + "." + (r.body.mail_error ? " The conductor was not notified: " + r.body.mail_error : "");
      a.msg = { cls: "ok", text: said };
      if (body.form !== "ask") { settled(r.body.state, said); return; }
    } else actFailed(r);
    redrawAct();
    focusAct("act-msg");
  }

  /* it left the park: the card goes at once, and a load begun before the write is dropped */
  function settled(state, said) {
    var d = dv.doc;
    dv.act.done = said;
    d.handover = null;
    d.state.state = state || d.state.state;
    d.state.park = null;
    renderDrill();
    focusAct("act-msg");
    dv.gen += 1;
    if (!dv.loading) loadDrill();
    refetch();
  }

  function actFailed(r) {
    var b = r.body || {};
    var text = r.status === 0 ? b.error + " It may or may not have been applied. This page shows the campaign's state once the dashboard answers."
      : b.status === "plan_expired" ? "The preview expired. Preview it again."
      : badCsrf(r) ? "The dashboard refused this page's credentials. Reload the page and try again."
      : b.error || "The dashboard failed (" + r.status + ").";
    dv.act.confirm = null;
    dv.act.msg = { cls: "err", text: text };
    if (r.status === 409 || r.status === 0) loadDrill();
  }

  /* SPEC-0625: the park's reason and headline, the full text collapsed, a row per finding */
  function parkBlock(d, park) {
    var box = el("div", "park");
    var detail = String(park.detail || ""), head = parkHeadline(detail);
    box.appendChild(row("park", park.reason + (head ? ": " + head : "")));
    if (head !== detail) {
      box.appendChild(remembered("park-text", "park-full", "full park text", [el("div", "park-text", detail)]));
    }
    var found = d.flow && !isErr(d.flow) ? d.flow.findings : null;
    if (Array.isArray(found) && found.length) {
      var list = el("div", "findings");
      found.forEach(function (g) { list.appendChild(findingRow(g)); });
      box.appendChild(list);
    }
    return box;
  }

  /* ---- the campaign's drawing and node selection (SPEC-0611, SPEC-0648) ---- */

  function viewWidth(svg) { return Number(svg.getAttribute("viewBox").split(" ")[2]); }

  /* SPEC-0615: the full graph scrolls sideways in its own box rather than shrink its text; the
     least width depends on the counts, so it is set here (CSSOM, the CSP allows no attribute) */
  function flowScroll(svg) {
    var box = el("div", "flow-scroll");
    svg.style.minWidth = viewWidth(svg) + "px";
    box.appendChild(svg);
    return box;
  }

  function flowOk(d) {
    return !!(d.flow_definition && !isErr(d.flow_definition) && d.flow && !isErr(d.flow) && d.flow.nodes);
  }

  /* SPEC-0658: what is opened shows in the pane, as a stack. From outside the pane an item
     replaces the stack, from inside it goes on top. */
  function pushItem(item, opener) {
    dv.stack.push({ item: item, opener: opener, top: 0 });
    dv.paneSig = null;
    dv.hl = null;               /* a removed row gets no `mouseleave` */
    hideTip();
    highlight();
  }

  function openOutside(item, opener, sel) {
    dv.sel = sel || null;
    dv.stack = [];
    pushItem(item, opener);
    renderRun();
    renderPane();
    showItem();
  }

  function openInside(item, opener) {
    pushItem(item, opener);
    renderPane();
    showItem();
  }

  function clearItems() {
    dv.sel = null;
    dv.stack = [];
    dv.paneSig = null;
    renderRun();
    renderPane();
  }

  /* the identity or notes item that is open, as its button's name */
  function openName() {
    var first = dv.stack[0];
    return first && ["ident", "notes"].indexOf(first.item.type) >= 0 ? first.item.name : null;
  }

  /* not reached and nothing to say about it */
  function opensNothing(b) {
    return (b.lines[0] === "not yet" || b.lines[0] === "not reached") && !b.about;
  }

  /* a box selects and opens in the pane; activating it again clears both. A box that has not been
     reached does nothing, unless it says what its step does (SPEC-0649). */
  function selectBox(b) {
    if (opensNothing(b)) return;
    var first = dv.stack[0] && dv.stack[0].item;
    /* an open box item of another round: this is not a second click on it */
    var other = !!first && first.type === "box" && first.round !== runLib.runModel(dv.doc, dv.round).round;
    if (dv.sel === b.id && first && !other) return clearItems();
    openReviewer(b, "box:" + b.id);
  }

  /* `+N` opens its reviewer, which lists every finding; it never closes it */
  function openReviewer(b, opener) {
    openOutside({ type: "box", id: b.id, round: runLib.runModel(dv.doc, dv.round).round }, opener, b.id);
  }

  /* a mark selects its reviewer and opens that finding */
  function openMark(b, key) {
    openOutside({ type: "finding", key: key }, "mark:" + b.persona + ":" + key, b.id);
  }

  /* SPEC-0617: a redraw replaces the buttons, so the focus follows the button's nwKey */
  function keyed(key, b) {
    b.nwKey = key;
    return b;
  }

  function findKey(node, key) {
    if (node.nwKey === key) return node;
    var kids = node.children || [];
    for (var i = 0; i < kids.length; i += 1) {
      var hit = findKey(kids[i], key);
      if (hit) return hit;
    }
    return null;
  }

  function putKeepingFocus(id, nodes) {
    var host = $(id), active = doc.activeElement;
    var key = active && active.nwKey !== undefined && host.contains(active) ? active.nwKey : null;
    put(id, nodes);
    var again = key === null ? null : findKey(host, key);
    if (again) again.focus({ preventScroll: true });
  }

  function flowNotes(o) {
    var other = o.other || [], u = o.unplaced;
    var out = other.length || (u && u.runs) ? [el("h3", "", "Other transitions")] : [];
    other.forEach(function (t) { out.push(el("p", "flow-other", t.from + " → " + t.to + " ×" + t.count)); });
    if (u && u.runs) {
      out.push(el("p", "", "Unplaced runs: " + u.runs + " · cost " +
                  (num(u.cost_usd) === null ? "not recorded" : formatUsd(u.cost_usd))));
    }
    (o.gaps || []).forEach(function (g) { out.push(el("p", "muted flow-gap", "gap: " + g)); });
    return out;
  }

  /* ---- the review loop's artifact dataflow (SPEC-0613): display only, all counting is the
     server's ---- */


  function known(v) { return v === null || v === undefined ? "not recorded" : String(v); }

  /* ---- the identity line, rounds and dataflow drawing (SPEC-0648) ---- */

  function toggleIdent(name) {
    if (openName() === name) return clearItems();
    openOutside({ type: name === "notes" ? name : "ident", name: name }, "ident-" + name);
  }

  function identButton(name, cls, tip, label, kids) {
    var b = keyed("ident-" + name, button("", "ident-btn " + cls, function () { toggleIdent(name); }));
    b.setAttribute("data-k", "ident-" + name);
    if (name === "time" || name === "cost") watch(b, "ident-" + name);    /* its own preview */
    else b.setAttribute("title", tip);
    b.setAttribute("aria-label", label);
    b.setAttribute("aria-expanded", openName() === name ? "true" : "false");
    kids.forEach(function (k) { b.appendChild(k); });
    return b;
  }

  function renderIdent(i) {
    var sig = JSON.stringify([i, openName()]);
    if (sig === dv.identSig) return;
    dv.identSig = sig;
    var gauge = [el("b", "", (i.near ? "▲ " : "") + i.spent)];
    if (i.fill !== null) {
      var bar = el("span", "cost-bar ident-gauge" + (i.near ? " is-near" : ""));
      bar.setAttribute("aria-hidden", "true");
      var part = function (cls, style, share) {
        var e = el("span", cls);
        e.style[style] = Math.round(share * 1e6) / 1e4 + "%";  /* CSSOM: no style attribute */
        bar.appendChild(e);
      };
      part("cost-first", "width", i.fill);
      if (i.tick !== null) part("cost-tick", "left", i.tick);
      gauge.push(bar);
    }
    gauge.push(el("span", "ident-of muted", i.of));
    var title = el("span", "ident-title", i.title);
    title.setAttribute("title", i.title);
    var who = [el("strong", "ident-label", i.label)];
    if (i.identity) {
      who = named(i.identity, dv.doc && dv.doc.project_slots,
                  presentName(i.identity, i.label, i.specId, dv.cid), "strong", true);
      who[1].classList.add("ident-label");
      who[1].classList.add("ident-name");
    }
    putKeepingFocus("drill-ident", who.concat([title, el("span", "ident-state", i.state),
      identButton("time", "ident-time", i.timeText, "Total time " + i.wall +
        (i.waiting ? ", " + i.waiting.text + " of it waiting" : "") + "; time per stage",
        [el("b", "", i.wall)].concat(i.waiting ? [el("span", "ident-wait muted", " " + i.waiting.text + " of it waiting")] : [])),
      identButton("cost", "ident-cost", i.costDetail, "Cost " + i.cost + "; cost, cap and typical cost", gauge)]
      .concat((i.checks || []).map(function (c) { return el("span", "ident-check muted", c); }))
      .concat(i.gaps.length ? [identButton("gaps", "ident-gaps msg err", "ledger incomplete: " + i.gaps.join("; "),
                                           "ledger incomplete; the gaps", [el("span", "", "ledger incomplete")])] : [])));
  }

  function notesCount(o) {
    return (o.other || []).length + (o.unplaced && o.unplaced.runs ? 1 : 0) + (o.gaps || []).length;
  }

  /* other transitions, unplaced runs and flow gaps open from the flow panel's header */
  function renderNotes(m) {
    var n = m.ok ? notesCount(dv.doc.flow) : 0;
    var sig = JSON.stringify([n, openName()]);
    if (sig === dv.notesSig) return;
    dv.notesSig = sig;
    var label = "Notes (" + n + ")";
    putKeepingFocus("drill-notes", n ? [identButton("notes", "tl-toggle", "Other transitions, unplaced runs and gaps", label,
                                                    [el("span", "", label)])] : []);
  }

  /* a host's inner size in whole pixels, never a fraction more: that would bring a scrollbar */
  function roomIn(host) {
    var r = host.getBoundingClientRect ? host.getBoundingClientRect() : null;
    var w = host.clientWidth || 0, h = host.clientHeight || 0;
    return { width: r && r.width ? Math.min(w, Math.floor(r.width)) : w,
             height: r && r.height ? Math.min(h, Math.floor(r.height)) : h };
  }

  function pickRound(n, newest) {
    dv.round = n === newest ? null : n;       /* picking the newest resumes following */
    renderRun();
    renderChart();
  }

  function renderRounds(m) {
    var nodes = m.rounds.map(function (r) {
      var b = keyed("round:" + r.n, button(r.mark ? r.mark + " " + r.n : r.n, "tl-toggle run-round",
                                           function () { pickRound(r.n, m.newest); }));
      b.setAttribute("data-k", "round:" + r.n);
      b.setAttribute("aria-label", "round " + r.n + (r.mark === "↩" ? ", sent back" : r.mark ? ", passed review" : ""));
      b.setAttribute("aria-pressed", r.n === m.round ? "true" : "false");
      return b;
    });
        putKeepingFocus("drill-rounds", nodes);
  }

  /* redrawn only when what it shows changes, its host's size included; the scroll position and
     the focus are kept */
  function renderRun(settled) {
    var d = dv.doc;
    if (!d || !$("drill-draw")) return;
    var m = runLib.runModel(d, dv.round);
    renderIdent(m.identity);
    renderNotes(m);
    var host = $("drill-draw"), thin = narrow(), room = roomIn(host);
    var sig = JSON.stringify([m.ok, m.rounds, m.round, m.boxes, m.back, m.letThrough, m.regate, m.kept, room.width,
                              thin ? "narrow" : room.height, dv.sel],
                             function (k, v) { return k === "runs" && Array.isArray(this.lines) ? undefined : v; });
                             /* a box's runs are not drawn */
    if (sig === dv.runSig) return;
    dv.runSig = sig;
    renderRounds(m);
    if (!m.ok) {
      put("drill-draw", [el("p", "muted", "flow not available")]);
      return;
    }
    var left = host.scrollLeft || 0, top = host.scrollTop || 0;
    var active = doc.activeElement;
    var key = active && active.nwKey !== undefined && host.contains(active) ? active.nwKey : null;
    hideTip();                  /* a removed box gets no `mouseleave` */
    put("drill-draw", [runLib.drawFlow(doc, m, { width: room.width, height: room.height, narrow: thin,
                                                  selected: dv.sel, watch: watch, onBox: selectBox, onMark: openMark,
                                                  onMore: function (b) { openReviewer(b, "more:" + b.persona); } })]);
    host.scrollLeft = left;
    host.scrollTop = top;
    var again = key === null ? null : findKey(host, key);
    if (again) again.focus({ preventScroll: true });
    highlight();
    /* the drawing's own scrollbar takes from the host: once more, to what it leaves */
    var after = roomIn(host);
    if (!settled && (after.width !== room.width || after.height !== room.height)) renderRun(true);
  }

  /* ---- the time chart, the findings pane and the preview (SPEC-0650) ---- */

  var NODE_BOX = { spec_write: "spec", spec_review: "spec_review", implement: "implement", gate_run: "gates",
                   gate_triage: "gate_triage", review_packet: "packet", collator: "collator",
                   review_triage: "review_triage", divergence: "divergence", close: "close" };

  if ($("drill-swap")) $("drill-swap").addEventListener("click", swapChart);
  /* Escape, from anywhere on the page: the pane goes back one level */
  function onKey(ev) {
    if (ev.key !== "Escape" || !dv.cid) return;
    var from = ev.target && (ev.target.tagName || ev.target.tag);
    if (from && /^(input|textarea|select)$/i.test(from)) return;       /* typing: not the pane's */
    hideTip();
    if (!dv.stack.length) return;
    if (ev.preventDefault) ev.preventDefault();
    closeItem();
  }
  doc.addEventListener("keydown", onKey);

  function narrow() {
    var w = env.innerWidth ? env.innerWidth() : 0;
    return w > 0 && w <= 820;
  }

  function renderSwap() {
    var d = dv.doc, parked = !!(d.state && !isErr(d.state) && d.state.park);
    var b = $("drill-swap");
    if (b) {
      b.classList[parked ? "remove" : "add"]("hidden");
      b.textContent = dv.chart ? "Decision" : "Time chart";
    }
    showCard("drill-chart", !parked || dv.chart);
    showCard("drill-state", !parked || !dv.chart);
  }

  function swapChart() {
    dv.chart = !dv.chart;
    renderSwap();
    renderChart();          /* it had no width while hidden */
  }

  function renderChart(settled) {
    var d = dv.doc, host = $("drill-chart");
    if (!d || !host) return;
    var m = panelsLib.chartModel(d);
    var round = m.ok ? runLib.runModel(d, dv.round).round : null;
    var thin = narrow(), room = roomIn(host);
    var width = Math.max(thin ? 280 : 0, room.width);     /* SPEC-0672: it fits a phone too */
    var sig = JSON.stringify([m.ok, m.bars, m.bands, m.diamonds, round, width, thin ? "narrow" : room.height]);
    if (sig === dv.chartSig) return;
    dv.chartSig = sig;
    hideTip();
    if (!m.ok) { put("drill-chart", [el("p", "muted", "time not available")]); return; }
    if (!m.bars.length) { put("drill-chart", [el("p", "muted", "no time recorded yet")]); return; }
    var left = host.scrollLeft || 0, top = host.scrollTop || 0;
    putKeepingFocus("drill-chart", [panelsLib.drawChart(doc, m, { width: width, height: room.height, narrow: thin,
      round: round, watch: watch, onBand: function (n) { pickRound(n, runLib.runModel(dv.doc, null).newest); },
      onOpen: openChart, onRow: openRow })]);
    host.scrollLeft = left;
    host.scrollTop = top;
    var after = roomIn(host);
    if (!settled && (after.width !== room.width || after.height !== room.height)) renderChart(true);
  }

  /* SPEC-0662: on a phone a chart row is the target; it follows the Replace rule */
  function openRow(name) {
    var first = dv.stack[0] && dv.stack[0].item;
    if (first && first.type === "row" && first.row === name) return clearItems();
    openOutside({ type: "row", row: name }, "row:" + name);
  }

  /* a chart row's visits, or the decisions, oldest first; null when it has none */
  function rowItem(d, name) {
    var chart = panelsLib.chartModel(d), decisions = name === "decision";
    var mine = decisions ? chart.diamonds.slice().sort(function (a, b) { return a.x - b.x; })
      : chart.bars.filter(function (b) { return b.row === name; }).sort(function (a, b) { return a.x0 - b.x0; });
    if (!mine.length) return null;
    var stage = chart.rows.filter(function (r) { return r[0] === name; })[0];
    return [el("h3", "", decisions ? "Decisions" : stage[1])].concat(mine.map(function (x) {
      var text = decisions ? x.time + " · " + x.kind
        : "Round " + x.round + " · " + x.duration + (x.timedOut ? " · timed out" : "") + (x.open ? " · current" : "");
      var b = keyed(x.key, button(text, "pane-row", function () {
        openInside({ type: decisions ? "decision" : "bar", key: x.key }, x.key);
      }));
      b.setAttribute("data-k", x.key);
      return b;
    }));
  }

  function openChart(key) {
    var bar = panelsLib.chartModel(dv.doc).bars.filter(function (b) { return b.key === key; })[0];
    if (!bar && !narrow()) return;      /* SPEC-0672: a decision is its preview; touch opens it */
    dv.sel = null;
    dv.stack = [];
    pushItem({ type: bar ? "bar" : "decision", key: key }, key);
    if (bar) {
      var rm = runLib.runModel(dv.doc, null);
      if (rm.rounds && rm.rounds.some(function (r) { return r.n === bar.round; })) pickRound(bar.round, rm.newest);
    }
    renderRun();
    renderPane();
    showItem();
  }

  /* after an open: the pane in the window, the focus on the way back */
  function showItem() {
    var card = $("drill-pane-card"), back = $("drill-pane") && findKey($("drill-pane"), "back");
    if (card && card.scrollIntoView) card.scrollIntoView({ block: "nearest" });
    if (back) back.focus({ preventScroll: true });
  }

  /* one level back, to the control that opened what is left */
  function closeItem() {
    var gone = dv.stack.pop();
    if (!gone) return;
    dv.paneSig = null;
    renderPane();
    renderRun();
    var hit = null;
    ["drill-pane", "drill-draw", "drill-chart", "drill-ident", "drill-notes"].forEach(function (id) {
      if (!hit && gone.opener && $(id)) hit = findKey($(id), gone.opener);
    });
    if (!hit) return;
    hit.focus({ preventScroll: true });
    if (hit.scrollIntoView) hit.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  function paneScroll() {
    var host = $("drill-pane");
    var kids = host ? host.children || [] : [];
    for (var i = 0; i < kids.length; i += 1) if (kids[i].classList.contains("pane-scroll")) return kids[i];
    return null;
  }

  function personasText(list) {
    return (list || []).map(function (p) { return runLib.personaName(p); }).join(", ");
  }

  function sevMark(kind) {
    var m = el("span", "pane-sev is-" + kind);
    m.setAttribute("aria-hidden", "true");
    return m;
  }

  function paneRow(r, rounds, pick) {
    var b = keyed("f:" + r.key, button("", "pane-row", pick || function () {
      openInside({ type: "finding", key: r.key }, "f:" + r.key);
    }));
    b.setAttribute("data-k", "f:" + r.key);
    b.setAttribute("aria-label", r.title + ", " + r.severity.replace(/_/g, " ") + ", " + r.cellsText +
                   (r.lastReview ? ", last review" : ""));
    b.appendChild(sevMark(r.kind));
    b.appendChild(el("span", "pane-title", r.title));
    if (r.lastReview) b.appendChild(el("span", "pane-tag", "last review"));
    if (rounds.length) {
      var cells = el("span", "pane-cells");
      cells.setAttribute("aria-hidden", "true");
      r.cells.forEach(function (c) {
        cells.appendChild(el("span", "pane-cell" + (c.mark ? " is-" + c.mark : ""), c.mark === "check" ? "✓" : ""));
      });
      b.appendChild(cells);
    }
    watch(b, "f:" + r.key);
    return b;
  }

  function paneList(m) {
    var head = el("div", "pane-head");
    head.appendChild(el("h2", "", "Findings"));
    if (m.ok) head.appendChild(el("span", "pane-total muted", m.total));
    head.appendChild(keyed("all", button("All events", "pane-all", function () { openInside({ type: "all" }, "all"); })));
    if (m.rounds.length) {
      var cols = el("span", "pane-cells pane-cols");
      cols.setAttribute("aria-label", "rounds " + m.rounds.join(", "));
      m.rounds.forEach(function (n) { cols.appendChild(el("span", "pane-cell", n)); });
      head.appendChild(cols);
    }
    var body = el("div", "pane-scroll");
    if (!m.ok) body.appendChild(el("p", "muted", "not available"));
    else if (!m.total) body.appendChild(el("p", "muted", "No findings recorded."));
    m.groups.forEach(function (g) {
      body.appendChild(el("h3", "pane-group", g.title + ", " + g.rows.length));
      g.rows.forEach(function (r) {
        body.appendChild(paneRow(r, m.rounds));
        if (r.attached) body.appendChild(panelsLib.strip(doc, r.attached));   /* beside the button */
      });
    });
    /* SPEC-0994: what no row has, and the decisions; entries, not buttons */
    [["Other pictures", m.other], ["Decisions", m.decisions]].forEach(function (g) {
      if (!g[1].length) return;
      body.appendChild(el("h3", "pane-group", g[0] + ", " + g[1].length));
      g[1].forEach(function (e) {
        var box = el("div", "pane-entry");
        box.appendChild(el("p", "pane-entry-title", e.title));
        if (e.severity) box.appendChild(el("p", "muted", e.severity.replace(/_/g, " ")));
        if (e.reason) box.appendChild(el("p", "", e.reason));
        box.appendChild(panelsLib.strip(doc, e));
        body.appendChild(box);
      });
    });
    return [head, body];
  }

  function itemLine(out, text, cls) { out.push(el("p", cls || "", text)); }

  /* "\u2014" is the endpoint's word for no verdict */
  function verdictOf(r) { return r.verdict_status === "\u2014" ? null : r.verdict_status; }

  /* a run's row, a button that opens the run */
  function runButton(r, name) {
    var b = keyed("run:" + r.run, button("", "pane-row pane-run", function () {
      openInside({ type: "run", id: r.run }, "run:" + r.run);
    }));
    b.setAttribute("data-k", "run:" + r.run);
    b.appendChild(el("span", "k", name));
    b.appendChild(el("span", "v", [name === String(r.run) ? runLib.personaName(r.persona) : null, r.status, verdictOf(r),
      typeof r.duration_s === "number" ? flowLib.duration(r.duration_s) : null,
      typeof r.cost_usd === "number" ? formatUsd(r.cost_usd) : null].filter(Boolean).join(" · ") || "not recorded"));
    return b;
  }

  function itemRuns(out, runs) {
    out.push(el("h3", "", "Runs"));
    if (!runs.length) itemLine(out, "none", "muted");
    runs.forEach(function (r) { out.push(runButton(r, String(runLib.personaName(r.persona) || r.run))); });
  }

  /* SPEC-0658: the box's total, and this campaign's typical run against the project's median,
     per leaf of the box's flow node; the figures are the whole campaign's, not the round's */
  function itemCost(out, d, b) {
    var costs = b.runs.filter(function (r) { return typeof r.cost_usd === "number"; });
    out.push(row("total cost", costs.length ? formatUsd(costs.reduce(function (n, r) { return n + r.cost_usd; }, 0))
                                            : "not recorded"));
    var medians = d.flow_medians && !isErr(d.flow_medians) ? d.flow_medians.nodes || {} : {};
    var defs = d.flow_definition && !isErr(d.flow_definition) ? d.flow_definition.nodes : [];
    var leaves = defs.filter(function (n) { return n.parent === b.node; });
    (leaves.length ? leaves : [{ id: b.node }]).forEach(function (n) {
      var t = medians[n.id];
      if (!t) return;
      itemLine(out, (b.persona ? "All reviewers, whole campaign" : "Whole campaign") +
               (leaves.length ? ", " + (n.label || n.id) : "") + ": typical " + flowLib.duration(t.own_s) +
               " · project median " + flowLib.duration(t.median_s) + (t.slow ? " · slower than typical" : ""),
               t.slow ? "item-slow" : "muted");
    });
  }

  /* the output of `current_run`, in the one element the tail writes into */
  function liveNodes(out, d) {
    var run = d.current_run, r = run ? runLib.runsById(d)[run] : null;
    out.push(el("h3", "", "Live output" + (run ? " · " + run + " · " + (r && runLib.personaName(r.persona) || "persona not recorded") : "")));
    out.push(tailEl);
  }

  /* for the current box or bar; an item that showed the output keeps it after the run ends */
  function itemLive(out, d, entry, current) {
    if (current) entry.live = d.current_run || null;
    if (current || (entry.live && entry.live === d.current_run)) liveNodes(out, d);
  }

  /* the run as the document has it, or only its id; null when the document no longer names it */
  function runItem(d, id) {
    var r = runLib.runsById(d)[id];
    var named = d.current_run === id || !!(d.facts && !isErr(d.facts) && (d.facts.visits || []).some(function (v) {
      return (v.runs || []).indexOf(id) >= 0;
    }));
    if (!r && !named) return null;
    r = r || { run: id };
    var out = [el("h3", "", "Run " + id)];
    [["persona", runLib.personaName(r.persona)], ["status", r.status], ["verdict status", verdictOf(r)],
     ["duration", typeof r.duration_s === "number" ? flowLib.duration(r.duration_s) : null],
     ["cost", typeof r.cost_usd === "number" ? formatUsd(r.cost_usd) : null]].forEach(function (x) {
      if (x[1] !== null && x[1] !== undefined && x[1] !== "") out.push(row(x[0], x[1]));
    });
    if (d.current_run === id) liveNodes(out, d);
    return out;
  }

  function identItem(d, name) {
    var i = runLib.runModel(d, dv.round).identity;
    if (name === "time") {
      var out = [el("h3", "", "Time per stage")];
      if (!i.time.length) itemLine(out, i.timeText, "muted");
      i.time.forEach(function (r) {
        out.push(row(r.name, flowLib.duration(r.seconds) + (r.name === "Parked" ? " · not in the total" : "")));
      });
      if (i.waiting) {                     /* SPEC-0794 */
        out.push(el("h3", "", "Waiting " + i.waiting.text));
        i.waiting.causes.forEach(function (c) { out.push(row(c[0], c[1])); });
      }
      return out;
    }
    if (name === "cost") {
      return [el("h3", "", "Cost")].concat(section(d.state, function (s) { return [costBar(s, d.flow, d.flow_medians)]; }));
    }
    return i.gaps.length ? [el("h3", "", "Gaps"), el("p", "msg err", "ledger incomplete: " + i.gaps.join("; "))] : null;
  }

  function notesItem(d) {
    if (!d.flow || isErr(d.flow) || !notesCount(d.flow)) return null;
    return [el("h3", "", "Notes")].concat(flowNotes(d.flow));
  }

  /* every run, then the story: nothing filtered */
  function allItem(d) {
    var out = [el("h3", "", "All events"), el("h3", "", "Runs")];
    out = out.concat(section(d.runs, function (rs) {
      var older = Array.isArray(d.older_runs) ? d.older_runs : null;
      var all = rs.concat(older || []);
      var rows = all.length ? all.map(function (r) { return runButton(r, String(r.run)); })
                            : [el("p", "muted", "no runs yet")];
      if (!older) rows.push(el("p", "muted", "older runs not available"));
      return rows;
    }));
    return out.concat(timelineNodes(d));
  }

  /* SPEC-0657: what a designed item's controls do, on SPEC-0658's stack; `dv.folds` outlives a
     redraw. Previous, next and a round's bar swap the item on top, keeping its way back. */
  function itemUi(entry, rounds) {
    function swap(item) {
      dv.stack[dv.stack.length - 1] = { item: item, opener: entry.opener, top: 0 };
      dv.paneSig = null;
    }
    return {
      id: JSON.stringify(entry.item), open: dv.folds, back: closeItem,
      backLabel: dv.stack.length > 1 ? "← Back" : "← Findings",
      go: function (key) {                      /* the focus stays on the arrow just used */
        swap({ type: "finding", key: key });
        renderPane();
      },
      row: function (r) {
        return paneRow(r, rounds, function () { openInside({ type: "finding", key: r.key }, "f:" + r.key); });
      },
      pick: function (n, target) {
        if (target) {
          swap(target);
          dv.sel = target.type === "box" ? target.id : null;
        }
        pickRound(n, runLib.runModel(dv.doc, null).newest);
        renderPane();
      }
    };
  }

  /* an open item's nodes, or null when it is no longer there */
  function itemNodes(d, pane, entry) {
    var it = entry.item;
    if (it.type === "run") return runItem(d, it.id);
    if (it.type === "ident") return identItem(d, it.name);
    if (it.type === "notes") return notesItem(d);
    if (it.type === "row") return rowItem(d, it.row);
    if (it.type === "all") return allItem(d);
    return null;
  }

  /* a box opened before the first round is that round's box once it starts */
  function inRound(d, it) {
    if (it.type !== "box" || it.round !== null) return it;
    var m = runLib.runModel(d, null);
    return m.ok && m.rounds.length ? { type: "box", id: it.id, round: m.rounds[0].n } : it;
  }

  /* SPEC-0658's part of a designed item: the lines as drawn and the live output above it, the
     runs and costs below */
  function itemExtras(d, entry) {
    var it = inRound(d, entry.item), above = [], below = [];
    if (it.type === "box") {
      var m = runLib.runModel(d, it.round);
      var b = m.ok && m.boxes.filter(function (x) { return x.id === it.id; })[0];
      if (b) {
        itemLive(above, d, entry, b.now);
        if (b.runs.length || !(b.off || b.idle)) {       /* never ran: nothing to fold */
          itemRuns(below, b.runs);
          itemCost(below, d, b);
        }
      }
    } else if (it.type === "bar") {
      var bar = panelsLib.chartModel(d).bars.filter(function (x) { return x.key === it.key; })[0];
      if (bar) {
        itemLive(above, d, entry, bar.open && !bar.parked);
        itemRuns(below, bar.runs);
      }
    }
    return { above: above, below: below };
  }

  /* where the reader is, in whichever list or item is on screen */
  function keepScroll() {
    var s = paneScroll();
    if (!s) return;
    if (s.nwEntry) s.nwEntry.top = s.scrollTop || 0;
    else dv.listTop = s.scrollTop || 0;
  }

  /* SPEC-0672: the mockup lists no runs in an opened item; they stay, folded, as the way to one */
  function runsFold(entry, nodes) {
    if (!nodes.length) return [];
    var key = JSON.stringify(entry.item) + "|runs", box = el("details", "it-more");
    box.open = !!dv.folds[key];
    box.addEventListener("toggle", function () { dv.folds[key] = !!box.open; });
    box.appendChild(keyed("runs", el("summary", "", "Runs and cost")));
    nodes.forEach(function (n) { box.appendChild(n); });
    return [box];
  }

  function renderPane() {
    var d = dv.doc, host = $("drill-pane");
    if (!d || !host) return;
    keepScroll();
    var pane = panelsLib.paneModel(d);
    var entry = null, nodes = null, model = null;
    while (dv.stack.length && !nodes && !model) {
      entry = dv.stack[dv.stack.length - 1];
      if (/^(finding|box|bar|decision)$/.test(entry.item.type)) model = itemsLib.itemModel(d, inRound(d, entry.item));
      else nodes = itemNodes(d, pane, entry);
      if (!nodes && !model) dv.stack.pop();          /* it is gone: back one level */
    }
    if (!nodes && !model) entry = null;
    var extra = model ? itemExtras(d, entry) : null;
    if (extra) nodes = extra.above.concat(extra.below);
    /* redrawn only when what it says changes; the live output is no part of that */
    var sig = JSON.stringify([dv.stack.map(function (e) { return e.item; }), model && itemsLib.wordsOf(model),
      nodes ? nodes.map(function (n) { return n === tailEl ? "" : n.textContent; }) : pane]);
    if (sig === dv.paneSig) {
      if (model) itemsLib.fit(host);                  /* its width may have changed */
      return;
    }
    dv.paneSig = sig;
    keepTail();
    var hadTail = doc.activeElement === tailEl;          /* moving it blurs it */
    var scroll;
    if (model) {
      var both = itemsLib.renderItem(doc, model, itemUi(entry, pane.rounds));
      scroll = both[1];
      var own = Array.prototype.slice.call(scroll.children), said = scroll.textContent;
      var above = extra.above.filter(function (n) { return n === tailEl || said.indexOf(n.textContent) < 0; });
      scroll.replaceChildren.apply(scroll, above.concat(own, runsFold(entry, extra.below)));
      scroll.nwEntry = entry;
      putKeepingFocus("drill-pane", both);
      itemsLib.fit(host);
    } else if (entry) {
      var back = keyed("back", button(dv.stack.length > 1 ? "← Back" : "← Findings", "tl-toggle pane-back", closeItem));
      var top = el("div", "pane-head item-head");     /* the designed items' containers and padding */
      top.appendChild(back);
      scroll = el("div", "pane-scroll item-body");
      nodes.forEach(function (n) { scroll.appendChild(n); });
      scroll.nwEntry = entry;
      putKeepingFocus("drill-pane", [top, scroll]);
    } else {
      var both = paneList(pane);
      scroll = both[1];
      putKeepingFocus("drill-pane", both);
    }
    scroll.scrollTop = entry ? entry.top : dv.listTop;
    if (hadTail && host.contains(tailEl)) tailEl.focus({ preventScroll: true });
    showTail();
    highlight();
  }

  /* ---- preview and highlight ---- */

  /* SPEC-0672: what a preview says, as the approved mockup words it: a bold first line, the rest */
  function spentOn(runs) {
    var known = (runs || []).map(function (r) { return r.cost_usd; }).filter(function (c) { return typeof c === "number"; });
    return known.length ? formatUsd(known.reduce(function (a, c) { return a + c; }, 0)) : "no cost recorded";
  }
  function ranFor(runs) {
    return (runs || []).reduce(function (a, r) { return a + (typeof r.duration_s === "number" ? r.duration_s : 0); }, 0);
  }
  function counted(n, one) { return n + " " + one + (n === 1 ? "" : "s"); }

  function boxPreview(d, m, bx) {
    var n = m.round, name = bx.persona ? bx.title + " reviewer" : bx.name || bx.title;
    var at_ = n === null ? "" : ", round " + n, took = runLib.dur(ranFor(bx.runs));
    var entry = m.entry || {}, c = entry.collation, p = entry.packet;
    if (bx.persona) {
      var every = (d.facts && d.facts.rounds || []).map(function (r) {
        var x = (r.reviewers || []).filter(function (y) { return y.persona === bx.persona; })[0];
        return x && typeof x.score === "number" ? x.score : null;
      }).filter(function (s) { return s !== null; });
      var now = ((runLib.reviewOf(d.facts, n) || {}).reviewers || [])
        .filter(function (y) { return y.persona === bx.persona; })[0];
      return [name + at_, now && typeof now.score === "number" ? "Score " + now.score + ", " + now.verdict : bx.lines[0],
              bx.runs.length ? took + ", " + spentOn(bx.runs) : "",
              every.length ? "Every round: " + every.join(", ") : ""];
    }
    if (bx.id === "spec") return ["Spec", bx.runs.length ? runLib.dur(bx.wall) + ", " + spentOn(bx.runs) : "Written before this campaign"];
    if (bx.id === "implement" && !bx.off) {
      return [name + at_, runLib.dur(bx.time) + ", " + spentOn(bx.runs), bx.lines[1] || ""];
    }
    if (bx.id === "gates" && !bx.off) return [name + at_, (bx.bad ? "Failed after " : "Passed in ") + runLib.dur(bx.time)];
    if (bx.id === "close" && !bx.off) return ["Closing", runLib.dur(bx.time) + " of final checks, rebase and merge"];
    if (bx.id === "packet" && p) {
      var prior = p.prior || {};
      return ["Review packet, " + (p.mode || "round " + n), "What every reviewer is given",
              "Earlier findings: " + (prior.open || 0) + " open, " + (prior.fixed || 0) + " fixed, " + (prior.waived || 0) + " waived"];
    }
    if (bx.id === "collator" && c) {
      return [name + at_, counted(c.raised, "finding") + " came in", c.merged + " merged as duplicates",
              (c.out_of_scope || 0) + " out of scope", c.in_scope + " kept"];
    }
    if (bx.id === "spec_review") {
      return bx.off ? [name, bx.about || "", bx.lines[0]] :
        [name, bx.runs.map(function (r) { return [r.verdict_status, runLib.dur(r.duration_s)].filter(Boolean).join(", "); }).join("\n"),
         "Raised " + bx.lines[0]];
    }
    if (bx.id === "gate_triage") {
      return bx.off ? [name, "Runs when a gate fails. No gate failed in this round"] :
        [name + at_, "The final checks failed, so it worked out why", took + ", " + spentOn(bx.runs)];
    }
    if (bx.id === "review_triage") {
      return bx.idle ? ["Review triage" + at_, "The triager had nothing to sort, so findings passed straight on"] :
        bx.off ? [name, bx.about, bx.lines[0]] : ["Review triage" + at_, bx.lines[0] + ", each with a reason"];
    }
    if (bx.id === "divergence") {
      return ["Divergence check", "Steps in when fix rounds keep raising new problems." +
              (bx.off ? " It did not here" : " " + bx.lines[0])];
    }
    return [name, n === null || opensNothing(bx) ? "" : "round " + n].concat(bx.lines);
  }

  function previewLines(key, row) {
    var d = dv.doc;
    if (key.indexOf("ident-") === 0) {
      var i = runLib.runModel(d, dv.round).identity;
      if (key === "ident-time") {
        return ["Where the time went"].concat(i.time.map(function (r) { return r.name + "  " + runLib.dur(r.seconds); }));
      }
      return key === "ident-cost" ? i.costTip : [];
    }
    if (key.indexOf("box:") === 0) {
      var m = runLib.runModel(d, dv.round);
      var bx = m.ok && m.boxes.filter(function (y) { return "box:" + y.id === key; })[0];
      return bx ? boxPreview(d, m, bx) : [];
    }
    if (key.indexOf("f:") === 0) {
      var f = (d.flow && d.flow.findings || []).filter(function (x) { return "f:" + x.key === key; })[0];
      /* the list says who raised it, a mark in the drawing (under that reviewer) its status */
      return f ? [f.title, [String(f.severity || "unrated").replace("_", " "), row ? personasText(f.personas) : runLib.isWaived(f) ? "waived" : f.status]
        .filter(Boolean).join(", ")] : [];
    }
    var chart = panelsLib.chartModel(d);
    var b = chart.bars.filter(function (x) { return x.key === key; })[0];
    if (b) {
      var said = (d.facts.lines || d.facts.steps || []).filter(function (s) {
        var t = Date.parse(s.ts);
        /* the accepted spec is the spec bar's line, though the next bar starts at that second */
        return (s.kind !== "spec_accepted" || b.stage === "Spec") &&
          b.visits.some(function (v) { return t >= Date.parse(v.start) && t <= Date.parse(v.end); });
      }).slice(-3).map(function (s) {
        var line = s.line || s.text;                 /* the event's own words, as the mockup's preview */
        return line.length > 130 ? line.slice(0, 130) + "…" : line;
      });
      return [(b.parked ? "Parked" : b.stage) + ", round " + b.round, b.from + " to " + b.to + ", " + b.duration,
              b.timedOut ? "Timed out" : ""].concat(said);
    }
    var x = chart.diamonds.filter(function (y) { return y.key === key; })[0];
    return x ? [x.time, x.text] : [];
  }

  function showTip(node, key) {
    var tip = $("drill-tip");
    if (!tip || !dv.doc || narrow()) return;
    var lines = previewLines(key, node.classList.contains("pane-row")).filter(Boolean);
    if (!lines.length) return;
    put("drill-tip", lines.map(function (t) { return el("div", "", t); }));
    tip.classList.remove("hidden");
    if (!node.getBoundingClientRect) return;
    var at = node.getBoundingClientRect(), own = tip.getBoundingClientRect();
    var w = env.innerWidth ? env.innerWidth() : 0, h = env.innerHeight ? env.innerHeight() : 0;
    var beside = node.classList.contains("pane-row");    /* a list row's preview stands left of it */
    var top = beside ? (h ? Math.min(at.top, h - own.height - 6) : at.top) : at.bottom + 6;
    if (!beside && h && top + own.height > h) top = at.top - own.height - 6;
    tip.style.left = Math.max(4, beside ? at.left - own.width - 12 :
                              w ? Math.min(at.left, w - own.width - 4) : at.left) + "px";   /* CSSOM */
    tip.style.top = Math.max(4, top) + "px";
  }

  function hideTip() {
    if ($("drill-tip")) $("drill-tip").classList.add("hidden");
  }

  /* a preview on hover and focus; a finding's also marks it in the drawing and the list */
  function watch(node, key) {
    function on() {
      if (key.indexOf("f:") === 0) { dv.hl = key.slice(2); highlight(); }
      showTip(node, key);
    }
    function off() {
      if (dv.hl !== null && key === "f:" + dv.hl) { dv.hl = null; highlight(); }
      hideTip();
    }
    node.addEventListener("mouseenter", on);
    node.addEventListener("focus", on);
    node.addEventListener("mouseleave", off);
    node.addEventListener("blur", off);
  }

  /* every mark of it, or its reviewer's `+N`; with neither, its node's box (for `reviewers`, those
     of its personas, or all of them when none is drawn) */
  function highlight() {
    var key = dv.hl, draw = $("drill-draw"), pane = $("drill-pane");
    var marked = false, boxes = [];
    function walk(node, fn) {
      Array.prototype.forEach.call(node && node.children || [], function (c) {
        if (c.classList) { fn(c); walk(c, fn); }
      });
    }
    function attr(n, name) { return n.getAttribute ? n.getAttribute(name) : null; }
    walk(pane, function (n) { n.classList.toggle("is-hl", key !== null && attr(n, "data-k") === "f:" + key); });
    walk(draw, function (n) {
      if (attr(n, "data-box")) boxes.push(n);
      var more = attr(n, "data-marks");
      var hit = key !== null && (attr(n, "data-mark") === key || (!!more && more.split(" ").indexOf(key) >= 0));
      if (hit) marked = true;
      if (attr(n, "data-mark") || more !== null && more !== undefined) n.classList.toggle("is-hl", hit);
    });
    var f = key !== null && dv.doc && dv.doc.flow && (dv.doc.flow.findings || []).filter(function (x) { return x.key === key; })[0];
    var want = [];
    if (f && !marked && f.node === "reviewers") {
      var drawn = boxes.map(function (n) { return attr(n, "data-box"); })
        .filter(function (id) { return id.indexOf("rev:") === 0; });
      want = (f.personas || []).map(function (p) { return "rev:" + p; })
        .filter(function (id) { return drawn.indexOf(id) >= 0; });
      if (!want.length) want = drawn;
    } else if (f && !marked && NODE_BOX[f.node]) want = [NODE_BOX[f.node]];
    boxes.forEach(function (n) { n.classList.toggle("is-hl", want.indexOf(attr(n, "data-box")) >= 0); });
  }

  /* SPEC-0433: the story (d.story, nw.campaign.story.v1) with a raw toggle (d.raw: seq ->
     text). Open state lives in dv.open by group/line id, so a refresh keeps it. */
  function hasStory(d) { return !!(d.story && !isErr(d.story) && Array.isArray(d.story.loops)); }

  function rawRows(d, seqs) {
    var raw = d.raw && !isErr(d.raw) ? d.raw : null;
    if (!raw) return [];
    return seqs.filter(function (q) { return raw[String(q)] !== undefined; })
      .map(function (q) { return el("div", "tl", raw[String(q)]); });
  }

  function allRaw(d) {
    var none = [el("p", "muted", "no events")];
    if (d.raw && !isErr(d.raw)) {
      var seqs = Object.keys(d.raw).map(Number).sort(function (a, b) { return b - a; });
      return seqs.length ? rawRows(d, seqs) : none;
    }
    return section(d.timeline, function (t) {
      return t.length ? t.slice().reverse().map(function (ev) { return el("div", "tl", ev.text); }) : none;
    });
  }

  function isOpen(id, dflt) { return dv.open[id] === undefined ? !!dflt : !!dv.open[id]; }

  function toggle(id, dflt) {
    dv.open[id] = !isOpen(id, dflt);
    renderPane();
  }

  function storyLine(d, line) {
    var kids = line.children || [];
    var open = isOpen(line.id, false);
    var wrap = el("div", "tl-item");
    if (line.folded) {                       /* SPEC-0629 */
      wrap.appendChild(keyed(line.id, button((open ? "▾ " : "▸ ") + line.text, "tl-line tone-bad", function () { toggle(line.id, false); })));
      if (open) line.folded.forEach(function (l) { wrap.appendChild(storyLine(d, l)); });
      return wrap;
    }
    var label = (open ? "▾ " : "▸ ") + line.text + (kids.length && !open ? "  [+" + kids.length + "]" : "");
    wrap.appendChild(keyed(line.id, button(label, "tl-line" + (line.tone ? " tone-" + line.tone : "") + (line.quiet ? " quiet" : ""),
                                          function () { toggle(line.id, false); })));
    if (open) {
      kids.forEach(function (c) { wrap.appendChild(el("div", "tl-kid" + (c.tone ? " tone-" + c.tone : "") + (c.waived ? " waived" : ""), c.text)); });
      rawRows(d, line.seqs || []).forEach(function (n) { n.classList.add("tl-raw"); wrap.appendChild(n); });
    }
    return wrap;
  }

  function storyNodes(d) {
    var loops = d.story.loops;
    if (!loops.length) return [el("p", "muted", "no events")];
    var lastLoop = loops[loops.length - 1], gs = lastLoop.groups || [];
    var dflt = {};
    if (gs.length) dflt[gs[gs.length - 1].id] = true;
    var said = gs.filter(function (g) { return (g.lines || []).length; });
    if (said.length) dflt[said[said.length - 1].id] = true;
    var out = [];
    loops.slice().reverse().forEach(function (lp) {
      var boxes = [];
      (lp.groups || []).slice().reverse().forEach(function (g) {
        var lines = g.lines || [];
        var open = isOpen(g.id, dflt[g.id]);
        var box = el("div", "tl-groupbox");
        box.appendChild(keyed(g.id, button((open ? "▾ " : "▸ ") + (g.header || g.title), "tl-group", function () { toggle(g.id, dflt[g.id]); })));
        if (open) {
          var quiet = lines.filter(function (l) { return l.quiet; });
          foldFailed(lines.filter(function (l) { return !l.quiet; })).forEach(function (l) { box.appendChild(storyLine(d, l)); });
          if (quiet.length) {
            var qid = "q" + g.id, qopen = isOpen(qid, false);
            box.appendChild(keyed(qid, button((qopen ? "▾ " : "▸ ") + "details (" + quiet.length + ")", "tl-line quiet", function () { toggle(qid, false); })));
            if (qopen) quiet.forEach(function (l) { box.appendChild(storyLine(d, l)); });
          }
          if (!lines.length) box.appendChild(el("p", "muted", "nothing yet"));
        }
        boxes.push(box);
      });
      if (parkedNow(d) && lp !== lastLoop) {     /* SPEC-0629: older loops start closed */
        var lid = "loop:" + lp.id, lopen = isOpen(lid, false);
        out.push(keyed(lid, button((lopen ? "▾ " : "▸ ") + (lp.header || lp.title), "tl-loop tl-loop-toggle", function () { toggle(lid, false); })));
        if (lopen) out = out.concat(boxes);
        return;
      }
      out.push(el("div", "tl-loop", lp.header || lp.title));
      out = out.concat(boxes);
    });
    return out;
  }

  function timelineNodes(d) {
    var story = hasStory(d);
    var nodes = [];
    if (story) {
      var bar = el("div", "tl-bar");
      bar.appendChild(el("span", "muted", dv.raw ? "raw ledger events, newest first" :
        (d.story.lines || 0) + " lines from " + (d.story.events || 0) + " events"));
      bar.appendChild(keyed("raw", button(dv.raw ? "story" : "raw", "tl-toggle", function () { dv.raw = !dv.raw; renderPane(); })));
      nodes.push(bar);
    }
    return nodes.concat(story && !dv.raw ? storyNodes(d) : allRaw(d));
  }

  /* ---- the live output (SPEC-0658): one element, kept across redraws of the pane ---- */

  var tailEl = el("div", "tail");
  tailEl.nwKey = "tail";
  tailEl.setAttribute("tabindex", "0");
  var tailAt = { end: true, top: 0 };

  /* read only while on screen; off screen the last position stands */
  function keepTail() {
    if (!(tailEl.clientHeight > 0)) return;
    tailAt.end = tailEl.scrollTop + tailEl.clientHeight >= tailEl.scrollHeight - 4;
    tailAt.top = tailEl.scrollTop;
  }

  function showTail() {
    tailEl.scrollTop = tailAt.end ? tailEl.scrollHeight || 0 : tailAt.top;
  }

  function resetTail() {
    var t = dv.tail;
    t.run = null; t.lines = []; t.ended = false; t.note = "";
    tailAt.end = true; tailAt.top = 0;
    renderTail();
  }

  function renderTail() {
    var t = dv.tail;
    var nodes = t.lines.map(function (l) { return el("div", "tl", l); });
    if (t.note) nodes.push(el("p", "muted", t.note));
    if (!nodes.length) nodes.push(el("p", "muted", "no live output"));
    keepTail();
    tailEl.replaceChildren.apply(tailEl, nodes);
    showTail();
  }

  function closeTail() {
    var t = dv.tail;
    t.gen += 1;
    if (t.ctrl) { try { t.ctrl.abort(); } catch (e) { /* closed */ } t.ctrl = null; }
    if (t.retry !== null) { env.clearTimeout(t.retry); t.retry = null; }
  }

  function pushLines(lines) {
    var t = dv.tail;
    lines.forEach(function (l) { t.lines.push(String(l)); });
    if (t.lines.length > TAIL_MAX_LINES) t.lines = t.lines.slice(t.lines.length - TAIL_MAX_LINES);
  }

  async function openTail(run) {
    closeTail();
    var t = dv.tail;
    if (t.run !== run) { t.lines = []; t.ended = false; tailAt.end = true; }
    t.run = run;
    t.note = "connecting…";
    renderTail();
    if (!env.abort || hidden()) { t.note = ""; renderTail(); return; }
    var gen = t.gen, cid = dv.cid;
    var ctrl = env.abort();
    t.ctrl = ctrl;
    var res;
    try {
      res = await env.fetch("/api/campaigns/" + encodeURIComponent(cid) + "/tail?run=" + encodeURIComponent(run),
                            { cache: "no-store", credentials: "same-origin", signal: ctrl.signal });
    } catch (e) { res = null; }
    if (gen !== t.gen) return;
    if (!res || res.status !== 200 || !res.body || !res.body.getReader) {
      t.ctrl = null;
      t.note = "tail unavailable" + (res ? " (" + res.status + ")" : "") + "; retrying";
      renderTail();
      t.retry = env.setTimeout(function () { t.retry = null; if (dv.cid === cid && !hidden()) openTail(run); }, 5000);
      return;
    }
    t.lines = [];
    t.note = "";
    var dec = new TextDecoder();
    var parser = createSseParser({
      event: function (ev) {
        var body = null;
        try { body = JSON.parse(ev.data); } catch (e) { return; }
        if (ev.type === "start") { if (body.header) pushLines([body.header]); }
        else if (ev.type === "lines") pushLines(body.lines || []);
        else if (ev.type === "end") { t.ended = true; t.note = "■ run ended (" + (body.status || "?") + ")"; }
      }
    });
    var reader = res.body.getReader();
    try {
      for (;;) {
        var r = await reader.read();
        if (gen !== t.gen) return;
        if (r.done) break;
        parser.push(dec.decode(r.value, { stream: true }));
        renderTail();
      }
    } catch (e) { /* dropped */ }
    if (gen !== t.gen) return;
    t.ctrl = null;
    if (!t.ended) {
      t.note = "tail interrupted; reconnecting";
      t.retry = env.setTimeout(function () { t.retry = null; if (dv.cid === cid && !hidden()) openTail(run); }, 3000);
    }
    renderTail();
  }

  function onVisibility() {
    ideas.visibility(hidden());
    system.visibility(hidden());
    if (hidden()) {
      clearPoll();
      clearTick();
      clearRoadTimer();
      clearDrillTimer();
      clearLive();                           /* a hidden tab holds no client slot */
      closeTail();
      lv.mode = "off";
      return;
    }
    visit();                                 /* SPEC-0975: before anything reads the stories */
    if (dv.cid) { dv.tail.run = dv.tail.ended ? dv.tail.run : null; loadDrill(); }
    loadRoad();
    st.visibleSince = env.now();
    chrome();                                /* SPEC-0673: old content is marked before any answer */
    clearPoll();
    var p = poll();
    armTick();
    if (env.live) {
      lv.backoff = BACKOFF_MIN_MS;
      lv.failed = false;
      var gen = lv.gen;                      /* a hide/show in between opens its own stream */
      p.then(function () { if (gen === lv.gen && !hidden()) openStream(); });
    }
  }

  /* SPEC-0434: the network came back (a phone off wifi, a laptop resumed): check at once */
  function onOnline() {
    if (hidden()) return;
    lv.backoff = BACKOFF_MIN_MS;
    poll();
    if (env.live && lv.mode !== "live") openStream();
  }

  function start() {
    dropFragmentToken();
    st.startedAt = st.visibleSince = env.now();
    doc.addEventListener("visibilitychange", onVisibility);
    if (env.webdriver) ["pointerdown", "keydown", "wheel", "touchstart"].forEach(function (type) {
      doc.addEventListener(type, onInput, { capture: true, passive: true });
    });
    if (env.listen) {
      env.listen("hashchange", route);
      env.listen("online", onOnline);
      env.listen("resize", function () { home.redraw(); system.redraw(); if (story) story.redraw(); });
    }
    visit();
    route();
    if (story) story.load();
    chrome();
    poll();
    armTick();
    if (env.live) openStream();
  }

  return { start: start, poll: poll, idle: function () { return st.inflight || Promise.resolve(); },
           liveMode: function () { return lv.mode; }, rev: function () { return st.rev; },
           route: route, drill: function () { return dv; }, open: function (key) { home.open(key, true); },
           ideaQueueControl: ideaQueueControl };
}

/* `?selftest=1` (SPEC-0402 / SPEC-0400 mobile check): layout and liveness facts written into
   <pre id="selftest"> as JSON, for a headless browser to read. Browser only. */
function selftest() {
  var d = window.document;
  var bad = [];
  Array.prototype.forEach.call(d.querySelectorAll("button, a, summary, input, textarea, select"), function (n) {
    var r = (n.closest("label") || n).getBoundingClientRect();   /* a label is the tap target */
    if (r.width === 0 && r.height === 0) return;          /* not displayed */
    if (r.height < 44) bad.push((n.tagName + "." + n.className + " " + (n.textContent || "").slice(0, 30)).trim() + " h=" + Math.round(r.height));
  });
  var out = {
    overflow: d.documentElement.scrollWidth > window.innerWidth,
    small_controls: bad,
    live: window.nwApp ? window.nwApp.liveMode() : null,
    rev: window.nwApp ? window.nwApp.rev() : null,
    inbox_buttons: d.querySelectorAll(".esc button").length,
    run_boxes: d.querySelectorAll("#drill-draw [data-box]").length,
    width: window.innerWidth
  };
  out.ok = !out.overflow && !bad.length && out.live === "live";
  var pre = d.getElementById("selftest");
  pre.textContent = JSON.stringify(out);
  pre.classList.remove("hidden");
}

if (typeof window !== "undefined") {
  var app = createApp({
    fetch: function (u, o) { return window.fetch(u, o); },
    document: window.document,
    storage: window.localStorage,
    location: window.location,
    history: window.history,
    now: function () { return Date.now(); },
    setTimeout: function (f, ms) { return window.setTimeout(f, ms); },
    clearTimeout: function (id) { window.clearTimeout(id); },
    visibility: function () { return window.document.visibilityState; },
    webdriver: function () { return window.navigator.webdriver === true; },
    innerHeight: function () { return window.innerHeight; },
    scrollBy: function (x, y) { window.scrollBy(x, y); },
    innerWidth: function () { return window.innerWidth; },
    onResize: function (fn) { window.addEventListener("resize", fn); },
    frame: function (fn) { window.requestAnimationFrame(fn); },
    live: typeof window.AbortController === "function" && typeof window.TextDecoder === "function",
    abort: function () { return new window.AbortController(); },
    listen: function (type, fn) { window.addEventListener(type, fn); },
    copy: function (text) {
      if (!window.navigator.clipboard) return false;
      return window.navigator.clipboard.writeText(text);
    },
    select: function (node) { window.getSelection().selectAllChildren(node); },
    csrf: function () {
      var m = window.document.querySelector('meta[name="nw-csrf"]');
      return m ? m.getAttribute("content") : null;
    }
  });
  window.nwApp = app;
  app.start();
  if (/(^\?|&)selftest=1(&|$)/.test(window.location.search)) window.setTimeout(selftest, 4000);
} else {
  module.exports = { createApp: createApp, createSseParser: createSseParser, healthLevel: healthLevel, assess: assess, displayAge: displayAge, formatAge: formatAge, formatUsd: formatUsd,
    parkCause: parkCause, foldFailed: foldFailed, roundsCaption: roundsCaption };
}
