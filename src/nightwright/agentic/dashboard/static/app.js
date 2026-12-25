"use strict";
/* SPEC-0413: the dashboard phone page. Polls GET /api/snapshot every 15 s with If-None-Match,
   pauses while the tab is hidden, and derives ages from the server's clock. (SPEC-0402) When
   env.live is set it reads GET /api/stream through fetch(); polling is the fallback.
   (SPEC-0428) No token: loopback needs no login, the tailnet is gated by whois server side; a
   #token= fragment from an old bookmark is removed and ignored. Writes carry the page's CSRF
   value (env.csrf(), the <meta name="nw-csrf"> the server fills in) as X-NW-CSRF.
   (SPEC-0429) The inbox answers escalations: choose / text / override -> plan -> confirm ->
   answer. (SPEC-0430) #/c/<cid> is a campaign drilldown with a live run tail.
   (SPEC-0635, SPEC-0638) #/roadmap shows the unfinished specs in project lanes from GET /api/roadmap, fetched only while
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
var TICK_MS = 1000;
var STALE_S = 60;                   /* SPEC-0434: the stale banner after this long unconfirmed */
var STALL_MS = 30000;               /* SPEC-0434: an open stream silent this long reads "stalled" */
var READ_MS = 10000;                /* SPEC-0434: request timeouts */
var ROAD_READ_MS = 30000;           /* SPEC-0635: a roadmap build can take more than READ_MS */
var DRILL_MS = 10000;                /* SPEC-0617: an open drilldown reloads this long after a load */
var DRILL_FINAL = ["MERGED", "ABANDONED"];  /* HANDED_OFF still moves: the sweep merges it */
var DRILL_REFUSED = [401, 403, 404];        /* not retried: no repeated refusals in the audit log */
var WRITE_MS = 20000;
var AGG_MS = 60000;                 /* SPEC-0614: a cold read goes through every ledger */
var GONE_MS = 60000;                /* SPEC-0434: an answered escalation stays hidden at most this long */
var MAX_EVENTS = 20;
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

function errorSections(snap) {
  var h = snap.health || {};
  var inbox = snap.inbox || {};
  var cands = [["stewards", h.stewards], ["herdr watch", h.herdr_watch]];
  ["totals", "slots", "gate_pools", "active", "needs_you", "conductor_handling", "waiting",
    "backlog", "delivered", "recent_events"].forEach(function (k) { cands.push([k, snap[k]]); });
  cands.push(["inbox.escalations", inbox.escalations], ["inbox.parks", inbox.parks]);
  return cands.filter(function (c) { return isErr(c[1]); }).map(function (c) { return c[0]; });
}

/* ---- the home model (SPEC-0621) ---- */

/* in row order; a campaign in several lists belongs to the first one */
var FLOW_LISTS = ["needs_you", "active", "conductor_handling", "waiting", "delivered"];

/* built from the rows the page shows, so the two cannot disagree */
function statusLine(totals, inflight, failed) {
  var bad = {};
  failed.forEach(function (f) { bad[f[0]] = true; });
  var n = { needs_you: 0, active: 0, conductor_handling: 0, waiting: 0 };
  inflight.forEach(function (e) { n[e.list] += 1; });
  var parts = [];
  if (bad.active) parts.push("running unknown");
  else if (n.active) parts.push(n.active + " running");
  if (bad.waiting) parts.push("waiting unknown");
  else if (n.waiting) parts.push(n.waiting + " waiting");
  var parked = n.needs_you + n.conductor_handling;
  if (bad.needs_you || bad.conductor_handling) parts.push("parked unknown");
  else if (parked) {
    parts.push(parked + " parked" + (!n.needs_you ? "" :
      " (" + n.needs_you + (n.needs_you === 1 ? " needs you)" : " need you)")));
  }
  if (!parts.length) parts.push("nothing in flight");
  if (isErr(totals)) parts.push("delivered unknown");
  else {
    var t = totals || {};
    if (num(t.ready) > 0) parts.push(t.ready + " queued");
    if (num(t.blocked) > 0) parts.push(t.blocked + " blocked");
    var by = t.finished_by_state || {};
    var d = (num(by.MERGED) || 0) + (num(by.HANDED_OFF) || 0);
    parts.push((d || "none") + " delivered in the last 24 h");
  }
  var line = parts.join(" \u00b7 ");
  return line.charAt(0).toUpperCase() + line.slice(1);
}

function doneSummary(totals, shown, failed) {
  if (failed.some(function (f) { return f[0] === "delivered"; })) return "Delivered: unavailable";
  if (isErr(totals)) return "Delivered: latest " + shown + " shown";
  var by = (totals || {}).finished_by_state || {};
  var d = (num(by.MERGED) || 0) + (num(by.HANDED_OFF) || 0);
  var a = num(by.ABANDONED) || 0;
  return "Delivered in the last 24 h: " + d + (a > 0 ? " \u00b7 " + a + " abandoned" : "") +
    (d + a > shown ? " \u00b7 latest " + shown + " shown" : "");
}

/* What the home page shows: `inflight` ({list, row}), `done` (delivered rows), `failed`
   ([list, {error}]), the status line and the delivered strip's summary. */
function homeModel(snap) {
  var seen = {}, inflight = [], done = [], failed = [];
  FLOW_LISTS.forEach(function (list) {
    var rows = snap[list];
    if (isErr(rows)) { failed.push([list, rows]); return; }
    (Array.isArray(rows) ? rows : []).forEach(function (r) {
      if (r.campaign) {
        if (seen["$" + r.campaign]) return;
        seen["$" + r.campaign] = true;
      }
      if (list === "delivered") done.push(r);
      else inflight.push({ list: list, row: r });
    });
  });
  return { inflight: inflight, done: done, failed: failed,
           line: statusLine(snap.totals, inflight, failed),
           doneSummary: doneSummary(snap.totals, done.length, failed) };
}

/* ---- an in-flight row in words (SPEC-0640) ---- */

var ORDINALS = ["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth", "Ninth", "Tenth"];
var PHASE_WORDS = { IMPLEMENTING: "building", GATING: "running tests", TRIAGING: "in triage",
  REVIEWING: "in review", CLOSING: "closing" };
var STAGE_ORDER = ["spec", "build", "tests", "review", "close", "delivered"];
var STAGE_LABELS = { spec: "Spec", build: "Build", tests: "Tests", review: "Review", close: "Close",
  delivered: "Delivered" };
var BOX_STAGES = ["build", "tests", "review"];

function waitsOn(row) { return typeof row.wait_text === "string" && row.wait_text !== ""; }

function isWaiting(row) { return row.state !== "PARKED" && (waitsOn(row) || row.state === "WAITING"); }

function waitLine(row) {
  return waitsOn(row) ? row.wait_text.charAt(0).toUpperCase() + row.wait_text.slice(1) : "Waiting";
}

function counted(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

function headline(row, p, n, open, build) {
  var state = row.state;
  var plain = !build || (!n && state === "CLOSING");     /* no attempt to speak of */
  var k = open ? n : n + 1;
  var which = k <= ORDINALS.length ? ORDINALS[k - 1] + " attempt" : "Attempt " + k;
  if (state === "SPEC_WRITING") return "Spec, being written";
  if (state === "SPEC_REVIEW") return "Spec, in review";
  if (state === "QUEUED") return "Queued";
  if (state === "OPENING") return "Opening";
  if (state === "DIVERGENCE_TRIAGE") return "After " + counted(n, "attempt") + ", in triage";
  if (state === "ABANDONED") return plain ? "Abandoned" : "Abandoned after " + counted(n, "attempt");
  if (state === "PARKED") {
    if (plain) return "Parked";
    return n ? "Parked after " + counted(n, "attempt") : "Parked before the first attempt";
  }
  if (state === "WAITING" || ((state === "GATING" || state === "CLOSING") && waitsOn(row))) {
    if (p.at === "spec") return "Spec, waiting";
    return plain ? "Waiting" : which + ", waiting";
  }
  if (!PHASE_WORDS[state]) return String(state || "");
  return plain ? "Closing" : which + ", " + PHASE_WORDS[state];
}

/* one sent-back attempt: how it ended, and the gauge's score when a review ended it */
function attemptChip(a, passScore) {
  var score = a.end === "review" ? num(a.score) : null;
  var chip = { kind: "chip", n: a.n, title: "Review", sub: "sent back", score: score, pass: num(passScore) };
  if (a.end === "tests") chip.title = "Tests failed";
  else if (a.end === "closing") chip.title = "Closing check failed";
  else if (a.end === "limit") { chip.title = "Sent back"; chip.sub = "limit reached"; }
  else if (score !== null) {
    chip.title = "Review " + score;
    if (num(a.to_fix) > 0) chip.sub = a.to_fix + " to fix";
    else if (chip.pass !== null) chip.sub = "below " + chip.pass;
  }
  return chip;
}

/* What an in-flight row says: `headline`, the send-back `phrase` and fix `rounds`, and the
   `track`'s items. Without a usable `progress` it is `available: false`. */
function progressModel(row) {
  var p = row.progress;
  if (!p || isErr(p)) {
    return { available: false, headline: String(row.state || ""), line: waitsOn(row) ? waitLine(row) : null };
  }
  var attempts = p.attempts || [], n = attempts.length;
  var last = n ? attempts[n - 1] : null;
  var open = last && !last.end ? last : null;
  var back = attempts.filter(function (a) { return a.end; });
  var stages = p.stages || [], at = p.at || null;
  var build = stages.indexOf("build") >= 0;
  var model = { available: true, headline: headline(row, p, n, open, build), phrase: null, rounds: null,
                track: [] };

  if (n) {
    var sent = back.length;
    var text = !sent ? "Not sent back" : sent === 1 ? "Sent back once" :
      sent === 2 ? "Sent back twice" : "Sent back " + sent + " times";
    var scored = attempts.filter(function (a) { return num(a.score) !== null; });
    if (sent && scored.length >= 2 && !(open && num(open.score) !== null)) {
      var latest = num(scored[scored.length - 1].score);
      var better = scored.slice(0, -1).every(function (a) { return latest > num(a.score); });
      text += better ? ", getting better" : ", not getting better";
    }
    model.phrase = { text: text, back: sent > 0 };
  }
  var left = num(p.fix_rounds_left);
  if (back.length && left !== null) {
    model.rounds = left === 0 ? "no fix rounds left" : counted(left, "fix round") + " left";
  }

  var abandoned = row.state === "ABANDONED";
  var held = row.state === "PARKED" ? "parked" : isWaiting(row) ? "waiting" : null;
  /* states that draw no attempt once all were sent back; QUEUED and the rest keep the idle box */
  var stopped = abandoned || ["PARKED", "WAITING", "DIVERGENCE_TRIAGE"].indexOf(row.state) >= 0 ||
    (held === "waiting" && (row.state === "GATING" || row.state === "CLOSING"));
  var line = null;
  if (held === "parked") {
    var reason = p.park_reason === "loop_exhausted" ? "no fix rounds left" :
      String(p.park_reason || "").replace(/_/g, " ");
    line = reason ? "Parked: " + reason : "Parked";
  } else if (held) line = waitLine(row);

  function status(stage) {
    if (held && stage === at) return held;
    if (stage === at) return abandoned ? "todo" : "current";
    return at && STAGE_ORDER.indexOf(stage) < STAGE_ORDER.indexOf(at) ? "done" : "todo";
  }
  function step(stage, state) { return { label: STAGE_LABELS[stage], status: state || status(stage) }; }
  function has(stage) { return stages.indexOf(stage) >= 0; }

  var spec = null;
  if (has("spec")) {
    spec = { kind: "spec", line: null, step: step("spec",
      !at && p.spec_rounds > 0 ? "done" : null) };
    if (p.spec_rounds >= 2) spec.step.rounds = p.spec_rounds + " rounds";
    model.track.push(spec);
  }
  var chips = back.map(function (a) { return attemptChip(a, p.pass_score); });
  if (chips.length > 4) {
    chips = [{ kind: "old", title: (chips.length - 3) + " earlier", sub: "all sent back" }]
      .concat(chips.slice(-3));
  }
  model.track = model.track.concat(chips);

  var box = null;
  if (build) {
    box = { kind: "box", n: null, idle: false, held: held, line: null, note: null, steps: [] };
    var inBox = BOX_STAGES.filter(has);
    if (open) {
      box.n = open.n;
      box.steps = inBox.map(function (s) { return step(s); });
      if (abandoned) box.note = "Abandoned";
    } else if (n && stopped) {
      if (row.state === "DIVERGENCE_TRIAGE") box.note = "Triage: fix rounds not converging";
      if (abandoned) box.note = "Abandoned";
    } else {
      box.idle = true;
      box.steps = inBox.map(function (s) { return step(s, held && s === at ? held : "todo"); });
    }
    model.track.push(box);
  }
  var end = { kind: "end", line: null, steps: ["close", "delivered"].filter(has).map(function (s) {
    return step(s);
  }) };
  model.track.push(end);
  if (line) {
    var host = box || (at === "spec" && spec) || end;
    host.line = { text: line, status: held };
  }
  return model;
}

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

/* conn: "ok" | "stale" | "error" | "denied" | "none" (nothing received yet) */
function assess(snap, conn) {
  if (!snap) {
    return { level: "grey", reason: conn === "denied" ? "no access" : conn === "error" ? "offline" : "loading" };
  }
  if (conn === "stale") return { level: "grey", reason: "stale" };
  if (conn === "error") return { level: "grey", reason: "offline" };
  if (conn === "denied") return { level: "grey", reason: "no access" };
  var h = snap.health || {};
  var runner = h.runner;
  var cond = h.conductor;
  var red = [];
  if (isErr(runner)) red.push("runner error");
  else if (!runner || !runner.lease || !runner.lease.held) red.push("runner down");
  if (isErr(cond)) red.push("conductor error");
  else if (!cond || !cond.pid) red.push("conductor down");
  if (red.length) return { level: "red", reason: red.join(", ") };
  var amber = [];
  if (runner.lease.stale) amber.push("stale lease");
  if (runner.draining) amber.push("draining");
  if (runner.runner_code && runner.runner_code.stale) amber.push("stale code");
  /* SPEC-0618: a park shows whoever owns it; needs_you only when the inbox counts nothing */
  var need = needCount(snap) || (Array.isArray(snap.needs_you) ? snap.needs_you.length : 0);
  if (need) amber.push(need + " need you");
  var parked = Array.isArray(snap.conductor_handling) ? snap.conductor_handling.length : 0;
  if (parked) amber.push(parked + " parked");
  var errs = errorSections(snap);
  if (errs.length) amber.push(errs.length + " section" + (errs.length === 1 ? "" : "s") + " in error");
  if (amber.length) return { level: "amber", reason: amber.join(", ") };
  return { level: "green", reason: "all good" };
}

function healthLevel(snap, conn) {
  return assess(snap, conn).level;
}

function labelOf(r) { return (r && (r.label || r.spec_id || r.campaign)) || "-"; }

/* SPEC-0627: what a home row calls its campaign: the label (plus the spec id when it differs)
   and the snapshot's spec title, on one line and never cut; "" when it would add nothing. */
function rowLabel(r) {
  var id = labelOf(r);
  if (r.spec_id && r.spec_id !== id) id += " " + r.spec_id;
  var title = typeof r.spec_title === "string" ? r.spec_title.replace(/\s+/g, " ").trim() : "";
  return { id: id, title: title === id ? "" : title };
}

function createApp(env) {
  var doc = env.document;
  /* SPEC-0610: the graph renderer (flow.js) */
  var flowLib = env.flow || (typeof window !== "undefined" ? window.nwFlow : require("./flow.js"));
  /* SPEC-0648: the campaign page's model and drawing (runpage.js) */
  var runLib = env.run || (typeof window !== "undefined" ? window.nwRun : require("./runpage.js"));
  var panelsLib = env.panels || (typeof window !== "undefined" ? window.nwPanels : require("./runpanels.js"));
  /* SPEC-0638: the roadmap's lane layout (lanes.js) */
  var lanesLib = env.lanes || (typeof window !== "undefined" ? window.nwLanes : require("./lanes.js"));
  if (env.onResize) env.onResize(function () { onRoadResize(); if (dv.cid && dv.doc) { hideTip(); renderRun(); renderChart(); } });
  doc.addEventListener("keydown", function (ev) { if (ev && ev.key === "Escape") closePanel(); });
  var st = {
    snap: null, rev: null, conn: "none", code: null, generatedMs: NaN,
    anchor: null, lastOk: null, startedAt: null, visibleSince: null,
    inflight: null, pollTimer: null, tickTimer: null, ages: [], shown: {}, csrf: null
  };
  /* SPEC-0402 stream state. mode: off (hidden or not started), polling (waiting to retry),
     reconnecting (a retry in flight), live. gen invalidates a superseded stream. */
  var lv = { mode: "off", gen: 0, ctrl: null, backoff: BACKOFF_MIN_MS, retryTimer: null,
             dogTimer: null, failed: false, openedAt: null };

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

  /* the server-clock time of the last confirmation (a 200 / 304 or any stream byte) */
  function asOfMs() {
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
     panel. `inboxSig` skips re-rendering the inbox while its data is unchanged, so typing is
     never interrupted by an unrelated snapshot. */
  var ui = {};
  var flash = [];
  var inboxSig = null;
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
    wrap.appendChild(c);
    wrap.appendChild(el("span", "", label));
    return wrap;
  }

  function rerenderInbox() {
    inboxSig = null;
    if (st.snap) renderNeeds(st.snap);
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

  async function confirmAnswer(e) {
    var u = uiOf(e.id);
    if (u.busy || !u.confirm) return;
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
      flash.unshift({ cls: "ok", text: clockS(env.now()) + " " + e.id + " answered: " + (r.body.summary || "") +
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
    var row2 = el("div", "actions");
    row2.appendChild(button(u.busy ? "Answering…" : "Confirm", "primary", function () { confirmAnswer(e); }));
    row2.appendChild(button("Cancel", "", function () { u.confirm = null; rerenderInbox(); }));
    box.appendChild(row2);
    return box;
  }

  function escNode(e, auto) {
    var u = uiOf(e.id);
    var d = el("div", "need esc");
    d.setAttribute("data-esc", String(e.id));
    var head = el("div", "head");
    head.appendChild(el("span", "id", e.id));
    if (e.campaign) head.appendChild(link(labelOf(e), e.campaign));
    else head.appendChild(el("span", "who", labelOf(e)));
    d.appendChild(head);
    if (auto) d.appendChild(el("p", "auto", "auto-applied: " + (e.auto_answer || "") + " — you may reverse it once"));
    d.appendChild(el("p", "question", e.question_text || e.question || ""));
    if (e.error) { d.appendChild(el("p", "muted", e.error)); return d; }
    (Array.isArray(e.facts) ? e.facts : []).forEach(function (f) { d.appendChild(el("p", "fact muted", "· " + f)); });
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
        opts.appendChild(button(label, "opt", function () { planAnswer(e, { form: "choose", choose: o.n }); }));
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

  function renderNeeds(snap) {
    var inbox = snap.inbox || {};
    var esc = inbox.escalations;
    var parks = inbox.parks;
    var auto = inbox.auto_applied;
    var hide = Object.keys(gone).filter(isGone);
    var sig = JSON.stringify([esc, parks, auto, flash, hide]);
    if (sig === inboxSig) return;
    inboxSig = sig;
    var nodes = [];
    var count = 0;
    flash.forEach(function (f) { nodes.push(el("p", "msg " + f.cls, f.text)); });
    if (isErr(esc)) nodes.push(muted("inbox.escalations", esc));
    else (esc || []).forEach(function (e) { if (isGone(e.id)) return; nodes.push(escNode(e, false)); count++; });
    if (isErr(parks)) nodes.push(muted("inbox.parks", parks));
    else (parks || []).forEach(function (p) {
      var park = p.park || {};
      var d = el("div", "need");
      d.appendChild(el("span", "id", "park"));
      if (p.campaign) d.appendChild(link(labelOf(p), p.campaign));
      else d.appendChild(el("span", "who", labelOf(p)));
      d.appendChild(el("p", "", park.reason + (park.detail ? ": " + park.detail : "")));
      if (p.fix) d.appendChild(el("p", "muted", p.fix));
      nodes.push(d);
      count++;
    });
    if (isErr(auto)) nodes.push(muted("inbox.auto_applied", auto));
    else (auto || []).forEach(function (e) { if (!isGone(e.id)) nodes.push(escNode(e, true)); });
    if (!count && !isErr(esc) && !isErr(parks)) nodes.push(el("p", "muted", "Nothing needs you."));
    put("needs", nodes);
  }

  function renderSpend(snap) {
    var t = snap.totals;
    if (isErr(t)) { put("spend", [muted("totals", t)]); return; }
    var s = el("p", "spend");
    s.appendChild(el("span", "k", "spend today "));
    s.appendChild(el("span", "v", formatUsd((t || {}).spend_today_usd)));
    put("spend", [s]);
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

  /* ---- in-flight rows (SPEC-0621, SPEC-0640) and the delivered strip ---- */

  var DONE_WORDS = { MERGED: "delivered", HANDED_OFF: "handed off", ABANDONED: "abandoned" };
  var flowSig = null;
  var flightFacts = [];   /* the facts block of each in-flight row, in row order */
  var doneSig = null;

  function addTitle(node, title) {
    node.classList.add("row-head");
    if (title) node.appendChild(el("span", "row-title", title)).setAttribute("title", title);
    return node;
  }

  var GLYPHS = { done: "\u2713", current: "", todo: "", parked: "!", waiting: "\u2026" };
  var STATUS_WORDS = { done: "done", current: "current", todo: "not started", parked: "parked",
    waiting: "waiting" };

  function glyph(status) {
    var i = el("i", "", GLYPHS[status]);
    i.setAttribute("aria-hidden", "true");
    return i;
  }

  function stepNode(step) {
    var node = el("span", "tk-step is-" + step.status);
    node.appendChild(glyph(step.status));
    node.appendChild(el("span", "", step.label));
    if (step.rounds) node.appendChild(el("em", "", step.rounds));
    node.appendChild(el("span", "sr", " " + STATUS_WORDS[step.status]));
    return node;
  }

  /* the parked or waiting line */
  function lineNode(line) {
    var node = el("span", "tk-step tk-line is-" + line.status);
    node.appendChild(glyph(line.status));
    node.appendChild(el("span", "", line.text));
    return node;
  }

  function attemptNumber(n) {
    var node = el("span", "tk-n");
    node.appendChild(el("span", "sr", "Attempt "));
    node.appendChild(el("span", "", n));
    return node;
  }

  /* a score's fill and the profile's pass line, by SVG attributes (no inline style); without a
     score a hatched placeholder */
  function gauge(score, pass) {
    var svg = doc.createElementNS(SVG_NS, "svg");
    svg.classList.add("tk-gauge");
    svg.setAttribute("viewBox", "0 0 12 100");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    if (score === null) {
      svg.classList.add("is-none");
      return svg;
    }
    var part = function (tag, attrs) {
      var e = doc.createElementNS(SVG_NS, tag);
      Object.keys(attrs).forEach(function (k) { e.setAttribute(k, String(attrs[k])); });
      svg.appendChild(e);
    };
    var within = function (v) { return Math.max(0, Math.min(100, v)); };
    part("rect", { x: 0, width: 12, y: 100 - within(score), height: within(score) });
    if (pass !== null) part("line", { x1: 0, x2: 12, y1: 100 - within(pass), y2: 100 - within(pass) });
    return svg;
  }

  function trackItem(item) {
    var li;
    if (item.kind === "spec") {
      li = el("li", "tk-spec");
      li.appendChild(stepNode(item.step));
    } else if (item.kind === "chip" || item.kind === "old") {
      li = el("li", item.kind === "old" ? "tk-chip is-old" : "tk-chip");
      if (item.kind === "chip") {
        li.appendChild(attemptNumber(item.n));
        li.appendChild(gauge(item.score, item.pass));
      }
      var words = li.appendChild(el("span", "tk-c"));
      words.appendChild(el("b", "", item.title));
      words.appendChild(el("span", "", item.sub));
    } else if (item.kind === "box") {
      li = el("li", "tk-box" + (item.idle ? " idle" : "") + (item.held ? " is-held" : ""));
      if (item.n !== null) li.appendChild(attemptNumber(item.n));
      item.steps.forEach(function (st) { li.appendChild(stepNode(st)); });
    } else {
      li = el("li", "tk-end");
      item.steps.forEach(function (st) { li.appendChild(stepNode(st)); });
    }
    if (item.line) li.appendChild(lineNode(item.line));
    if (item.note) li.appendChild(el("span", "muted", item.note));
    return li;
  }

  /* one row without its facts: the drilldown control (id, title, headline) and, beside it, the
     track, so that the list is not flattened inside a button */
  function flightMain(r) {
    var main = el("div", "flight-main");
    var head = main.appendChild(r.campaign ? link("", r.campaign) : el("div", ""));
    head.classList.remove("camp");
    head.classList.add("flight-head");
    var name = rowLabel(r);
    var title = head.appendChild(el("span", ""));
    title.appendChild(el("span", "flight-id", name.id));
    addTitle(title, name.title);
    var model = progressModel(r);
    var say = head.appendChild(el("span", "say"));
    say.appendChild(el("strong", "", model.headline));
    if (!model.available) {
      say.appendChild(el("span", "muted", "flow not available"));
      if (model.line) say.appendChild(el("span", "say-wait", model.line));
      return main;
    }
    if (model.phrase) say.appendChild(el("span", model.phrase.back ? "say-back" : "", model.phrase.text));
    if (model.rounds) say.appendChild(el("span", "muted", model.rounds));
    var track = main.appendChild(el("ol", "track"));
    track.setAttribute("aria-label", "Progress of " + name.id);
    model.track.forEach(function (item) { track.appendChild(trackItem(item)); });
    if (r.campaign) {
      track.classList.add("is-linked");
      track.addEventListener("click", function () { head.click(); });
    }
    return main;
  }

  function factNodes(list, r) {
    var a = r.activity || {};
    var who = r.state === "PARKED" ? (list === "needs_you" ? "Needs you" : "Conductor")
      : isWaiting(r) ? "Waiting"
      : a.kind === "run" ? String(a.persona || "run").replace(/_/g, " ").replace(/^./, function (c) {
        return c.toUpperCase();
      })
      : a.kind === "gates" ? (r.state === "CLOSING" ? "Closing" : "Tests") : "Idle";
    var cost = num(r.cost_usd) || 0, cap = num(r.cap_usd);
    var spent = cap === null || cap <= 0 ? formatUsd(cost) + " \u00b7 no cap"
      : formatUsd(cost) + " of " + formatUsd(cap) + (cost >= cap ? ", at cap" : "");
    var age = list === "active" ? ageNode("p", "muted", "age ", r.age_s)
      : list === "waiting" ? ageNode("p", "muted", "waiting ", r.waiting_s)
      : ageNode("p", "muted", "parked ", r.park_age_s);
    return [el("p", "", who), el("p", "", spent), age];
  }

  /* Rows are redrawn only when what one shows changes, so keyboard focus survives ticks; the
     facts are refilled on every render, because render() drops the ticking ages. */
  function renderFlows(snap, model) {
    var failed = model.failed.filter(function (f) { return f[0] !== "delivered"; });
    var cards = model.inflight.map(function (e) {
      var r = e.row;
      return { campaign: r.campaign, label: r.label, spec_id: r.spec_id, spec_title: r.spec_title,
               state: r.state, why: r.why, progress: r.progress, wait_text: r.wait_text };
    });
    var sig = JSON.stringify([cards, failed]);
    if (sig !== flowSig) {
      flowSig = sig;
      flightFacts = [];
      var nodes = cards.map(function (c) {
        var line = el("div", "flight-row");
        line.appendChild(flightMain(c));
        flightFacts.push(line.appendChild(el("div", "flight-facts")));
        return line;
      });
      failed.forEach(function (f) { nodes.push(muted(f[0], f[1])); });
      if (!nodes.length) nodes.push(el("p", "muted", "Nothing in flight."));
      put("flow", nodes);
    }
    model.inflight.forEach(function (e, i) {
      flightFacts[i].replaceChildren.apply(flightFacts[i], factNodes(e.list, e.row));
    });
  }

  /* the <details> itself is never touched, so a strip the reader opened stays open */
  function renderDone(model) {
    setText("done-summary", model.doneSummary);
    var failed = model.failed.filter(function (f) { return f[0] === "delivered"; });
    var rows = model.done.map(function (r) {
      return { campaign: r.campaign, label: r.label, spec_id: r.spec_id, spec_title: r.spec_title,
               state: r.state, cost_usd: r.cost_usd };
    });
    var sig = JSON.stringify([rows, failed]);
    if (sig === doneSig) return;
    doneSig = sig;
    var nodes = rows.map(function (r) {
      var item = el("div", "done-item");
      var name = rowLabel(r);
      var head = r.campaign ? link(name.id, r.campaign) : el("span", "", name.id);
      item.appendChild(addTitle(head, name.title));
      item.appendChild(el("span", "muted", DONE_WORDS[r.state] || r.state));
      item.appendChild(el("span", "muted", formatUsd(r.cost_usd)));
      return item;
    });
    failed.forEach(function (f) { nodes.push(muted(f[0], f[1])); });
    if (!nodes.length) nodes.push(el("p", "muted", "Nothing finished."));
    put("done", nodes);
  }

  function renderHealth(snap) {
    var h = snap.health || {};
    var nodes = [];
    var runner = h.runner;
    if (isErr(runner)) nodes.push(muted("runner", runner));
    else {
      var lease = (runner && runner.lease) || {};
      var r = el("div", "row");
      r.appendChild(el("span", "k", "runner"));
      if (!lease.held) r.appendChild(el("span", "v", "down"));
      else {
        r.appendChild(el("span", "v", lease.host ? lease.pid + "@" + lease.host : String(lease.pid)));
        /* heartbeat_age_s resets on every heartbeat and rev ignores it, so across 304s the page
           cannot tick it as an age that only grows: show it (ticking) only for a stale lease,
           whose flip is part of rev and so arrives as a 200. */
        if (lease.stale) {
          r.appendChild(ageNode("span", "v", "heartbeat ", lease.heartbeat_age_s));
          r.appendChild(el("span", "v", "stale lease"));
        } else r.appendChild(el("span", "v", "heartbeat ok"));
      }
      if (runner && runner.draining) r.appendChild(el("span", "v", "draining"));
      if (runner && runner.runner_code && runner.runner_code.stale) r.appendChild(el("span", "v", "stale code"));
      nodes.push(r);
    }
    var cond = h.conductor;
    if (isErr(cond)) nodes.push(muted("conductor", cond));
    else {
      var lag = cond && num(cond.lag);
      nodes.push(row("conductor", (cond && cond.pid ? String(cond.pid) : "down") + (lag ? " · lag " + lag : "")));
    }
    var sts = h.stewards;
    if (isErr(sts)) nodes.push(muted("stewards", sts));
    else {
      var list = Array.isArray(sts) ? sts : [];
      nodes.push(row("stewards", list.length ? list.length + " · " + list.map(function (s) { return s.address; }).join(", ") : "none"));
    }
    var hw = h.herdr_watch;
    if (isErr(hw)) nodes.push(muted("herdr watch", hw));
    else if (hw === null || hw === undefined) nodes.push(row("herdr watch", "n/a"));
    else nodes.push(row("herdr watch", hw.running ? "running" + (hw.pid ? " (" + hw.pid + ")" : "") : "not running"));
    put("health", nodes);
  }

  function clock(ts) {
    var d = new Date(ts);
    if (isNaN(d.getTime())) return "--:--";
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    return p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function renderEvents(snap) {
    var evs = snap.recent_events;
    if (isErr(evs)) { put("events", [muted("recent events", evs)]); return; }
    if (!Array.isArray(evs) || !evs.length) { put("events", [el("p", "muted", "No recent events.")]); return; }
    put("events", evs.slice(-MAX_EVENTS).reverse().map(function (e) {
      var d = el("div", "event");
      var when = el("span", "when", clock(e.ts));
      if (typeof e.ts === "string") when.setAttribute("title", e.ts);
      d.appendChild(when);
      d.appendChild(el("span", "what", e.summary || e.type + " " + labelOf(e)));
      return d;
    }));
  }

  function render() {
    var snap = st.snap;
    st.ages = [];
    st.generatedMs = Date.parse(snap.generated_at);
    /* Time since the last successful poll (200 or 304), not since generated_at: on a quiet
       queue rev does not change, so generated_at stays old while every poll confirms it. */
    st.ages.push({ node: $("updated"), fn: function () {
      if (st.lastOk === null) return "waiting for data";
      var since = Math.max(0, (env.now() - st.lastOk) / 1000);
      return "data as of " + clockS(asOfMs()) + " · checked " + formatAge(since) + " ago";
    } });
    var model = homeModel(snap);
    setText("statusline", model.line);
    renderSpend(snap);
    renderNeeds(snap);
    renderFlows(snap, model);
    renderDone(model);
    renderHealth(snap);
    renderEvents(snap);
    updateAges();
  }

  /* ---- connection chrome: dot, reason, banner ---- */

  function isStale() {
    if (st.conn !== "ok" && st.conn !== "none") return false;
    var ref = Math.max(st.lastOk === null ? st.startedAt : st.lastOk, st.visibleSince || 0);
    return env.now() - ref > STALE_S * 1000;
  }

  function connState() { return st.conn === "ok" && isStale() ? "stale" : st.conn; }

  function chrome() {
    var cs = st.conn === "none" && isStale() ? "stale" : connState();
    var a = assess(st.snap, cs);
    var dot = $("dot");
    if (st.shown.dot !== a.level) {
      ["green", "amber", "red", "grey"].forEach(function (c) { dot.classList.remove(c); });
      dot.classList.add(a.level);
      st.shown.dot = a.level;
    }
    setText("reason", a.reason);
    $("reason").title = a.reason;      /* SPEC-0647: a long reason is ellipsized */
    var msg = "";
    if (cs === "denied") msg = st.code === 403 ? MSG_403 : MSG_401;
    else if (cs === "error") msg = MSG_ERR;
    else if (cs === "stale") {
      var since = st.lastOk === null ? st.startedAt : st.lastOk;
      msg = "No update for " + Math.max(0, Math.floor((env.now() - since) / 1000)) + " s" +
        (st.lastOk === null ? "." : ": data as of " + clockS(asOfMs()) + ".");
    }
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
    st.pollTimer = env.setTimeout(function () { st.pollTimer = null; poll(); }, POLL_MS);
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
    st.snap = body;
    st.rev = rev;
    pruneGone(body);
    render();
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
                        READ_MS, function (res) { return res.status === 200 ? readJson(res) : null; });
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
    if (lv.mode === "live") return st.lastOk !== null && env.now() - st.lastOk > STALL_MS ? "stalled" : "live";
    if (st.conn === "error" || st.conn === "denied") return "offline";
    return lv.mode === "reconnecting" ? "reconnecting" : "polling";
  }

  function indicator() {
    var n = $("live");
    if (!n) return;
    var label = liveLabel();
    setText("live", label);
    ["live", "stalled", "polling", "reconnecting", "offline"].forEach(function (c) { n.classList.toggle("is-" + c, c === label); });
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
  var INTERNAL_PROJECT = "Meta-Tools";           /* rules.INTERNAL_PROJECT: not named on a row */
  var rd = { open: false, gen: 0, etag: null, inflight: null, again: false, timer: null, view: null,
             plans: 0, framed: false };
  var SVG_NS = "http://www.w3.org/2000/svg";
  /* an old #/roadmap/<project> link shows the same view */
  function routeIsRoad() { return /^#\/roadmap(?:\/[^&]*)?$/.test(String(env.location.hash || "")); }
  function clearRoadTimer() {
    if (rd.timer !== null) { env.clearTimeout(rd.timer); rd.timer = null; }
  }
  function routeRoad() {
    var open = routeIsRoad();
    if (open === rd.open) return;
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
        showRoad(doc200, []);
        if (why === "rev") wait = ROAD_RETRY_MS;  /* the server may not have looked again yet */
      } else {
        showRoad(null, [el("p", "msg err", "Can't load the roadmap (" + (res.status || "unreachable") +
                                           (body && body.error ? ": " + body.error : "") + ").")]);
      }
      if (rd.again) { rd.again = false; return loadRoad("rev"); }
      if (!hidden()) rd.timer = env.setTimeout(function () { rd.timer = null; loadRoad(); }, wait);
    })();
    rd.inflight = p;
    return p;
  }
  /* SPEC-0636: one response's writes (a new document, the message) with the reading position
     kept: the selected element, else the first block or head that stays in its lane and column,
     stays where it was. */
  function showRoad(d, msg) {
    var plan = d ? planRoad(d) : null;
    var anchor = roadAnchor(plan);
    var before = anchor && anchor.button.getBoundingClientRect().top;
    if (plan) patchRoad(plan);
    put("road-msg", msg);
    if (plan) drawLines();
    if (!anchor || !env.scrollBy) return;
    var after = anchor.button.getBoundingClientRect().top;
    if (after !== before) env.scrollBy(0, after - before);
  }
  /* What is shown: one entry per row (by `key`), the lanes, and what the reader chose. */
  function roadView() {
    if (!rd.view) {
      rd.view = { rows: new Map(), lanes: new Map(), order: [], shown: [], selected: null,
                  open: new Set(), first: el("p", "road-first"),
                  empty: el("p", "muted", "No unfinished work."), last: el("p", "road-last muted"),
                  panel: null };
    }
    return rd.view;
  }

  /* ---- which lane (SPEC-0638) ---- */
  function specNo(id) { return String(id).replace(/^SPEC-/, ""); }
  function shortName(r) { return r.short_title || r.id; }
  function byId(a, b) { return a.id < b.id ? -1 : a.id > b.id ? 1 : 0; }
  function closable(r) { return !!(r.parts && r.parts.closable); }
  function allRejected(r) { return !!(r.parts && r.parts.total && r.parts.rejected === r.parts.total); }
  function liveState(r) { return !!r.state && ["MERGED", "HANDED_OFF", "ABANDONED"].indexOf(r.state) < 0; }
  function inTheWay(r) { return r.needs.length > 0 || r.cycle.length > 0 || r.section === "blocked"; }

  function roadModel(d) {
    var rows = [];
    (function walk(list) {
      list.forEach(function (r) { rows.push(r); walk(r.children); });
    })([].concat.apply([], d.sections.map(function (s) { return s.rows; })));
    var specs = rows.filter(function (r) { return r.kind !== "epic"; });
    var epics = rows.filter(function (r) { return r.kind === "epic"; }).sort(byId);
    function at(r) { return r.project + "\n" + r.id; }
    var epicAt = new Map(), own = new Map(), loose = [];
    epics.forEach(function (e) { epicAt.set(at(e), e); own.set(e, []); });
    function parentOf(r) { return r.parent ? epicAt.get(r.project + "\n" + r.parent.id) : undefined; }
    specs.forEach(function (r) {
      var p = parentOf(r);
      if (p) own.get(p).push(r.key); else loose.push(r.key);
    });
    function openEpics(e) { return epics.filter(function (c) { return parentOf(c) === e; }); }
    var held = lanesLib.holds(specs), lanes = [];
    epics.filter(function (e) { return own.get(e).length; })
      .sort(function (a, b) { return own.get(b).length - own.get(a).length || byId(a, b); })
      .forEach(function (e) {
        lanes.push({ key: e.key, type: "project", epic: e, ids: own.get(e),
                     graph: lanesLib.layout(specs, own.get(e)), solo: [], also: openEpics(e) });
      });
    if (loose.length) {
      var all = lanesLib.layout(specs, loose), tied = new Set();
      all.edges.forEach(function (x) { tied.add(x.from); tied.add(x.to); });
      /* a cycle has no line between its members: one tied member brings the others along */
      var rowAt = new Map(specs.map(function (r) { return [r.key, r]; }));
      var tiedAt = new Set(Array.from(tied, function (k) { return at(rowAt.get(k)); }));
      loose.forEach(function (k) {
        var r = rowAt.get(k);
        if (r.cycle.some(function (id) { return tiedAt.has(r.project + "\n" + id); })) tied.add(k);
      });
      var solo = [];
      all.columns.forEach(function (cells) {
        cells.forEach(function (c) { if (c.key && !tied.has(c.key)) solo.push(c.key); });
      });
      lanes.push({ key: "loose", type: "loose", ids: loose, solo: solo,
                   graph: lanesLib.layout(specs, loose.filter(function (k) { return tied.has(k); })) });
    }
    var cards = epics.filter(function (e) { return !own.get(e).length; })
      .sort(function (a, b) { return closable(b) - closable(a) || byId(a, b); })
      .map(function (e) {
        var p = e.progress, open = openEpics(e), words;
        var count = p.finished + " of " + p.total + " finished" +
                    (p.rejected > 0 ? ", " + p.rejected + " rejected" : "");
        if (allRejected(e)) words = "All parts rejected";
        else if (closable(e)) words = count;
        else if (open.length) {
          words = count + ". Waits for " + open.map(shortName).join(", ") + " to close";
        } else if (!e.parts || !e.parts.total) words = "No parts yet";
        else words = count;
        return { epic: e, words: words };
      });
    if (cards.length) lanes.push({ key: "closing", type: "closing", cards: cards });
    var clear = specs.filter(function (r) { return !inTheWay(r); }).length;
    /* SPEC-0639: each card is closable, waiting on an open child, or not ready */
    var ready = cards.filter(function (c) { return closable(c.epic); }).length;
    var waiting = cards.filter(function (c) {
      return !closable(c.epic) && openEpics(c.epic).length;
    }).length;
    return { rows: rows, specs: specs, lanes: lanes, held: held, clear: clear,
             closable: ready, waiting: waiting, unready: cards.length - ready - waiting };
  }

  /* ---- words and marks ---- */
  function campaignWords(r) {
    if (r.section === "parked") return "Parked";
    if (r.section === "queued") return "Queued";
    return r.section === "running" ? "Running: " + String(r.state).toLowerCase() : null;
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
  /* `nw queue roadmap`'s own words; `parts` is false where a bar or a card already says it */
  function marks(r, parts) {
    var words = stateWords(r);
    return [r.project !== INTERNAL_PROJECT ? r.project : null,
            r.needs.length && (r.state === "QUEUED" || r.state === "WAITING") ? "queued" : null,
            r.cycle.length && words.indexOf("In a cycle") < 0 ? "cycle with " + r.cycle.join(", ") : null,
            r.park_reason ? "parked: " + r.park_reason : null,
            r.hold,
            r.blocked_by.length ? "blocked: " + r.blocked_by.join("; ") : null,
            r.ticked_not_closed && words.indexOf("Built") !== 0 ? "ticked, not closed" : null,
            parts && r.parts ? r.parts.finished + "/" + r.parts.total + " parts finished" +
              (r.parts.rejected > 0 ? ", " + r.parts.rejected + " rejected" : "") : null,
            r.action && r.action.requested_at ? "close requested" : null,
            r.note].filter(Boolean);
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
  /* `[class, text]` pairs as spans, rebuilt only when they differ; the space keeps the words
     apart when read out */
  function setParts(node, parts) {
    var text = JSON.stringify(parts);
    if (node.nwParts === text) return;
    node.nwParts = text;
    var nodes = [];
    parts.forEach(function (p) { nodes.push(el("span", p[0], p[1]), doc.createTextNode(" ")); });
    node.replaceChildren.apply(node, nodes);
  }
  /* a row's elements: its block, head name or card, and its action area, which the panel shows */
  function roadEntry() {
    var e = { button: el("button"), data: null,
              /* SPEC-0637: the action area, its open preview and the last result */
              act: el("div", "road-act"), actSig: null, id: null, action: null, preview: null,
              msg: null, busy: false };
    e.button.setAttribute("type", "button");
    e.button.setAttribute("aria-pressed", "false");
    e.button.addEventListener("click", function (ev) {
      if (rd.view.selected === e) select(null);
      else {
        select(e);
        if (ev && ev.detail === 0) rd.view.panel.box.focus();    /* a keyboard click */
      }
    });
    return e;
  }
  /* Match the new document's rows to the shown entries; nothing on the page is written here. */
  function planRoad(d) {
    var view = roadView(), model = roadModel(d), entries = new Map(), taken = new Set(),
        keys = new Set(model.rows.map(function (r) { return r.key; }));
    function take(r, entry) { entries.set(r.key, entry); taken.add(entry); }
    model.rows.forEach(function (r) { if (view.rows.has(r.key)) take(r, view.rows.get(r.key)); });
    /* a key changed (a campaign gained a spec id, a second loose campaign): same campaign */
    var vanished = new Map();
    view.rows.forEach(function (e, key) {
      if (e.data.campaign && !keys.has(key)) vanished.set(e.data.campaign, e);
    });
    model.rows.forEach(function (r) {
      if (entries.has(r.key)) return;
      var entry = r.campaign ? vanished.get(r.campaign) : null;
      take(r, entry && !taken.has(entry) ? entry : roadEntry());
    });
    var places = new Map();                       /* entry -> lane and column, in page order */
    model.lanes.forEach(function (lane) {
      function put(key, col) { places.set(entries.get(key), lane.key + ":" + col); }
      if (lane.epic) put(lane.epic.key, "head");
      if (lane.cards) lane.cards.forEach(function (c) { put(c.epic.key, "card"); });
      if (lane.graph) {
        lane.graph.columns.forEach(function (cells, i) {
          cells.forEach(function (c) { if (c.key) put(c.key, i); });
        });
        lane.solo.forEach(function (key) { put(key, "solo"); });
      }
    });
    return { d: d, model: model, entries: entries, places: places };
  }
  function onScreen(e) {
    var top = $("topbar").getBoundingClientRect().bottom, bottom = env.innerHeight ? env.innerHeight() : 0;
    var box = e.button.getBoundingClientRect();
    return box.bottom > top && box.top < bottom;
  }
  /* Without a plan nothing moves. */
  function roadAnchor(plan) {
    var view = rd.view;
    if (!view) return null;
    var chosen = view.selected;
    if (chosen && (!plan || plan.places.has(chosen)) && onScreen(chosen)) return chosen;
    return view.order.find(function (e) {
      return onScreen(e) && (!plan || plan.places.get(e) === e.place);
    }) || null;
  }

  function roadLane(key) {
    var lane = { box: el("section", "road-lane"), head: el("div", "road-head"), title: el("h3"),
                 fold: null, words: el("p", "road-words"), bar: el("div", "road-bar"),
                 counts: el("p", "road-counts muted"), also: el("p", "road-also muted"),
                 body: el("div", "road-body"), scroll: el("div", "road-scroll"),
                 graph: el("div", "road-graph"), solo: el("div", "road-solo"),
                 cards: el("div", "road-cards"), svg: doc.createElementNS(SVG_NS, "svg"),
                 cols: [], gaps: new Map(), edges: [], drawn: null };
    lane.svg.setAttribute("aria-hidden", "true");
    lane.svg.classList.add("road-lines");
    lane.bar.setAttribute("role", "img");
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
    setCls(lane.box, "road-lane" + (open ? " is-open" : ""));
  }
  function paintBlock(e, r, held, inLane, sources) {
    var n = held[r.key];
    var written = r.needs.filter(function (id) { return !inLane.has(r.project + "\n" + id); });
    var all = sources.concat(written).sort();
    var parts = [["road-id", specNo(r.id)], ["road-title", shortName(r)], ["road-state", stateWords(r)]];
    marks(r, true).forEach(function (m) { parts.push(["road-mark", m]); });
    if (n >= 2) parts.push(["road-holds", "Holds up " + n]);
    if (written.length) parts.push(["road-wait is-wide", "Waits for " + written.map(specNo).join(", ")]);
    if (all.length) parts.push(["road-wait is-narrow", "Waits for " + all.map(specNo).join(", ")]);
    setParts(e.button, parts);
    setCls(e.button, "road-block " + tone(r, !inTheWay(r) && !liveState(r)) +
           (n ? " road-h" + Math.min(n, 6) : ""));
  }
  function paintProject(lane, spec, plan) {
    var r = spec.epic, p = r.progress, e = plan.entries.get(r.key);
    setParts(e.button, [["road-title", shortName(r)]]);
    setCls(e.button, "road-name " + tone(r, false));
    var words = [];
    if (stateWords(r)) words.push(["road-state", stateWords(r)]);
    marks(r, false).forEach(function (m) { words.push(["road-mark", m]); });
    if (r.needs.length) words.push(["road-wait", "Waits for " + r.needs.map(specNo).join(", ")]);
    setParts(lane.words, words);
    setKids(lane.title, [e.button]);
    var counts = [p.finished + " of " + p.total + " finished"];
    var rest = [p.started ? p.started + " started" : null,
                p.not_started ? p.not_started + " not started" : null].filter(Boolean);
    if (rest.length) counts.push(rest.join(", "));
    if (p.rejected > 0) counts.push(p.rejected + " rejected");
    setAttr(lane.bar, "aria-label", p.finished + " finished, " + p.started + " started, " +
            p.not_started + " not started");
    var sig = [p.finished, p.started, p.not_started].join();
    if (lane.bar.nwSig !== sig) {           /* one segment a spec: widths without inline styles */
      lane.bar.nwSig = sig;
      var segs = [];
      [["is-finished", p.finished], ["is-started", p.started], ["is-rest", p.not_started]].forEach(function (s) {
        for (var i = 0; i < s[1]; i += 1) segs.push(el("i", s[0]));
      });
      lane.bar.replaceChildren.apply(lane.bar, segs);
    }
    setParts(lane.counts, counts.map(function (c) { return ["road-count", c]; }));
    var also = spec.also.length ? "Also waits for " + spec.also.map(shortName).join(", ") : "";
    setLine(lane.also, also);
    return [lane.title, lane.fold, lane.words, lane.bar, lane.counts].concat(also ? [lane.also] : []);
  }
  function paintPlain(lane, name, count) {
    setLine(lane.title, name);
    setLine(lane.counts, count);
    return [lane.title, lane.fold, lane.counts];
  }
  function paintGraph(lane, spec, plan) {
    var rows = new Map(plan.model.specs.map(function (r) { return [r.key, r]; }));
    var inLane = new Set(spec.ids.map(function (k) {     /* ids repeat across projects */
      var r = rows.get(k);
      return r.project + "\n" + r.id;
    }));
    function block(key) {
      var e = plan.entries.get(key), r = rows.get(key);
      var sources = spec.graph.edges.filter(function (x) { return x.to === key; })
        .map(function (x) { return rows.get(x.from).id; });
      paintBlock(e, r, plan.model.held, inLane, sources);
      return e.button;
    }
    var gaps = new Map();
    lane.edges = spec.graph.edges.map(function (x) {
      return { from: plan.entries.get(x.from), to: plan.entries.get(x.to), gaps: [] };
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
    setKids(lane.graph, cols.length ? [lane.svg].concat(cols) : []);
    setKids(lane.solo, spec.solo.map(block));
    return (cols.length ? [lane.scroll] : []).concat(spec.solo.length ? [lane.solo] : []);
  }
  function paintCards(lane, spec, plan) {
    setKids(lane.cards, spec.cards.map(function (c) {
      var r = c.epic, e = plan.entries.get(r.key);
      var parts = [["road-title", shortName(r)], ["road-words-card", c.words]];
      if (stateWords(r)) parts.push(["road-state", stateWords(r)]);
      marks(r, false).forEach(function (m) { parts.push(["road-mark", m]); });
      if (r.needs.length) parts.push(["road-wait", "Waits for " + r.needs.map(specNo).join(", ")]);
      setParts(e.button, parts);
      setCls(e.button, "road-card " + (liveState(r) ? tone(r, false) : closable(r) ? "is-go" : ""));
      return e.button;
    }));
    return [lane.cards];
  }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
  function patchRoad(plan) {
    var view = rd.view, d = plan.d, s = d.summary, m = plan.model, focus = doc.activeElement;
    if (!focus || !$("road-list").contains(focus)) focus = null;
    var held = focus && view.panel && view.panel.box.contains(focus) ? focus : null;
    var scrolls = [];
    view.lanes.forEach(function (lane) { scrolls.push([lane.scroll, lane.scroll.scrollLeft]); });
    var waiting = m.specs.length - m.clear;
    setLine(view.first, plural(m.clear, "spec has", "specs have") + " nothing in their way, " +
            waiting + (waiting === 1 ? " is" : " are") + " waiting, " +
            plural(m.closable, "project is", "projects are") + " ready to close. " +
            s.running + " running, " + (s.queued ? s.queued + " queued" : "nothing queued") + ", " +
            plural(s.slots.free, "free slot", "free slots") + ".");
    setLine(view.last, s.finished + " finished \u00b7 open ideas: " + (s.ideas === null ? "unknown" : s.ideas));
    view.rows = plan.entries;
    view.specs = m.specs;
    view.data = m.rows;
    m.rows.forEach(function (r) {
      var e = plan.entries.get(r.key);
      e.data = r;
      e.id = r.id;
      e.action = r.action || null;
      if (e.preview && (!e.action || e.action.kind !== e.preview.kind)) e.preview = null;
      paintAct(e);
    });
    var lanes = new Map(), nodes = [view.first];
    if (!m.rows.length) nodes.push(view.empty);
    m.lanes.forEach(function (spec) {
      var lane = view.lanes.get(spec.key) || roadLane(spec.key);
      lanes.set(spec.key, lane);
      paintFold(lane, spec.key);
      var head, body;
      if (spec.type === "project") head = paintProject(lane, spec, plan);
      else if (spec.type === "loose") head = paintPlain(lane, "Not in a project", plural(spec.ids.length, "spec", "specs"));
      else head = paintPlain(lane, "Ready to close", [plural(m.closable, "project", "projects"),
        m.waiting ? m.waiting + " waiting" : "", m.unready ? m.unready + " not ready" : ""]
        .filter(Boolean).join(", "));
      body = spec.cards ? paintCards(lane, spec, plan) : paintGraph(lane, spec, plan);
      setKids(lane.head, head);
      setKids(lane.body, body);
      setKids(lane.box, [lane.head, lane.body]);
      nodes.push(lane.box);
    });
    nodes.push(view.last);
    view.lanes = lanes;
    view.order = [];
    plan.places.forEach(function (place, e) { e.place = place; view.order.push(e); });
    if (view.selected && !plan.places.has(view.selected)) view.selected = null;
    if (view.selected) nodes.push(paintPanel());
    setKids($("road-list"), nodes);
    paintSelection();
    scrolls.forEach(function (x) { if (x[0].scrollLeft !== x[1]) x[0].scrollLeft = x[1]; });
    restoreFocus(focus, held);
  }
  /* the element that had the focus, or what stands for it now */
  function restoreFocus(focus, held) {
    if (!focus) return;
    var list = $("road-list"), target = list.contains(focus) ? focus : null;
    if (!target && held && rd.view.selected) {
      var panel = rd.view.panel;
      target = (focus.nwKey && (findKey(panel.box, focus.nwKey) || findKey(panel.box, "msg"))) ||
        (focus === panel.link && panel.newLink) || rd.view.selected.button;
    }
    if (target && doc.activeElement !== target) target.focus({ preventScroll: true });
  }

  /* ---- selection and the panel ---- */
  function select(e) {
    var view = rd.view, was = view.selected;
    view.selected = e;
    var anchor = e || was, before = anchor && anchor.button.getBoundingClientRect().top;
    /* only the panel moves: re-inserting the lanes would drop the focus and their scroll */
    var list = $("road-list");
    if (e) {
      var box = paintPanel();
      if (!list.contains(box)) list.appendChild(box);
    } else if (view.panel && list.contains(view.panel.box)) list.removeChild(view.panel.box);
    paintSelection();
    drawLines();
    if (anchor && env.scrollBy) {
      var after = anchor.button.getBoundingClientRect().top;
      if (after !== before) env.scrollBy(0, after - before);
    }
  }
  function closePanel() {
    var was = rd.view && rd.view.selected;
    if (!was) return;
    select(null);
    was.button.focus({ preventScroll: true });
  }
  function paintPanel() {
    var view = rd.view, e = view.selected, r = e.data;
    if (!view.panel) {
      var box = el("aside", "road-panel"), close = button("Close", "road-close", closePanel);
      box.setAttribute("tabindex", "-1");
      box.setAttribute("aria-label", "Selected");
      view.panel = { box: box, info: el("div", "road-info"), close: close, link: null, newLink: null,
                     sig: null };
    }
    var p = view.panel, names = new Map();
    view.data.forEach(function (o) { if (o.project === r.project) names.set(o.id, shortName(o)); });
    function list(ids) {
      return ids.map(function (id) { return specNo(id) + (names.has(id) ? " " + names.get(id) : ""); }).join("; ");
    }
    var lines = [["road-title-full", r.title || r.id]];
    marks(r, true).forEach(function (m) { lines.push(["road-mark", m]); });
    if (r.spec_status) lines.push(["", "Status: " + r.spec_status]);
    lines.push(["", r.needs.length ? "Waits for " + list(r.needs) : "Nothing in its way"]);
    if (r.frees_ids.length) lines.push(["", "Holds up " + list(r.frees_ids)]);
    var also = r.also_needs.filter(function (id) { return r.needs.indexOf(id) < 0; });
    if (also.length) lines.push(["", "Also needs " + list(also)]);
    if (r.parent) lines.push(["", "Part of: " + r.parent.id + (r.parent.title ? " " + r.parent.title : "")]);
    var sig = JSON.stringify([r.id, stateWords(r), lines, r.campaign]);
    if (sig !== p.sig) {
      p.sig = sig;
      var top = el("p", "road-panel-head");
      top.appendChild(el("strong", "", r.id));
      top.appendChild(doc.createTextNode(" "));
      top.appendChild(el("span", "road-state", stateWords(r)));
      var nodes = [top].concat(lines.map(function (l) { return el("p", l[0], l[1]); }));
      p.link = p.newLink;
      p.newLink = r.campaign ? link("Open campaign " + r.campaign, r.campaign) : null;
      if (p.newLink) nodes.push(p.newLink);
      p.info.replaceChildren.apply(p.info, nodes);
    }
    setKids(p.box, [p.close, p.info, e.act]);
    return p.box;
  }
  /* the chosen row, and for a block its whole chain lit with the rest dimmed */
  function paintSelection() {
    var view = rd.view, e = view.selected, picking = !!e && e.data.kind !== "epic";
    var lit = picking ? lanesLib.chain(view.specs, e.data.key) : new Set();
    view.rows.forEach(function (o) {
      setAttr(o.button, "aria-pressed", String(o === e));
      o.button.classList.toggle("is-selected", o === e);
      o.button.classList.toggle("is-lit", picking && lit.has(o.data.key));
    });
    $("road-list").classList.toggle("is-picking", picking);
  }

  /* ---- the lines ---- */
  function drawLines() {
    if (!rd.view) return;
    rd.view.lanes.forEach(drawLane);
  }
  function drawLane(lane) {
    var origin = lane.graph.getBoundingClientRect(), paths = [];
    function top(e) { return e.button.getBoundingClientRect().top; }
    function slot(list, edge, pick) {
      var sorted = list.slice().sort(function (a, b) { return top(pick(a)) - top(pick(b)); });
      return (sorted.indexOf(edge) + 1) / (sorted.length + 1);
    }
    lane.edges.forEach(function (edge) {
      var a = edge.from.button.getBoundingClientRect(), b = edge.to.button.getBoundingClientRect();
      var out = lane.edges.filter(function (x) { return x.from === edge.from; });
      var into = lane.edges.filter(function (x) { return x.to === edge.to; });
      var px = a.right - origin.left, py = a.top - origin.top + a.height * slot(out, edge, function (x) { return x.to; });
      var x2 = b.left - origin.left - 2, y2 = b.top - origin.top + b.height * slot(into, edge, function (x) { return x.from; });
      var d = "M" + px + " " + py;
      edge.gaps.forEach(function (gap) {            /* flat through each column in between */
        var z = gap.getBoundingClientRect(), zx = z.left - origin.left, zy = z.top - origin.top + z.height / 2;
        d += "C" + (px + 30) + " " + py + " " + (zx - 30) + " " + zy + " " + zx + " " + zy +
             "L" + (zx + z.width) + " " + zy;
        px = zx + z.width;
        py = zy;
      });
      d += "C" + (px + 30) + " " + py + " " + (x2 - 30) + " " + y2 + " " + x2 + " " + y2;
      var lit = edge.from.button.classList.contains("is-lit") && edge.to.button.classList.contains("is-lit");
      paths.push([d, lit], ["M" + (x2 - 6) + " " + (y2 - 4) + "L" + x2 + " " + y2 + "L" + (x2 - 6) + " " + (y2 + 4), lit]);
    });
    var sig = JSON.stringify(paths);
    if (sig === lane.drawn) return;
    lane.drawn = sig;
    lane.svg.replaceChildren.apply(lane.svg, paths.map(function (p) {
      var path = doc.createElementNS(SVG_NS, "path");
      path.setAttribute("d", p[0]);
      if (p[1]) path.classList.add("is-lit");
      return path;
    }));
  }
  function onRoadResize() {
    if (!rd.view || rd.framed) return;
    rd.framed = true;                                 /* at most once a frame */
    env.frame(function () { rd.framed = false; drawLines(); });
  }
  /* ---- add to queue / ask to close (SPEC-0637) ---- */
  /* Writes only what changed; an open preview is not rebuilt by a refresh. */
  function paintAct(e) {
    var a = e.action, pre = e.preview;
    var sig = JSON.stringify([pre ? pre.n : a, e.busy, e.msg]);
    if (sig === e.actSig) return;
    e.actSig = sig;
    var nodes = [];
    function add(node, key) { node.nwKey = key; nodes.push(node); return node; }
    /* focus can be put on these, also on the node a later paint makes in their place */
    function landing(node, key) { node.setAttribute("tabindex", "-1"); return add(node, key); }
    function act(text, cls, key, fn) {
      var b = button(text, cls, fn);
      b.nwKey = key;
      if (e.busy) b.setAttribute("aria-disabled", "true");
      return b;
    }
    if (e.msg) landing(el("p", "msg " + e.msg.cls, e.msg.text), "msg").setAttribute("role", "status");
    if (pre) {
      var box = landing(el("div", "road-preview"), "preview"), bar = el("div", "road-choices");
      [pre.res.summary].concat(pre.res.effects || []).forEach(function (line, i) {
        box.appendChild(el("p", i ? "" : "road-summary", line));
      });
      bar.appendChild(act("Confirm", "road-confirm", "confirm", function () { applyRow(e); }));
      bar.appendChild(act("Cancel", "road-cancel", "cancel", function () {
        if (e.busy) return;
        e.preview = null;
        repaintAct(e, "go");
      }));
      box.appendChild(bar);
    } else if (a && a.requested_at) {
      add(el("p", "", "Close requested " + String(a.requested_at).slice(0, 10) + " " +
             clock(a.requested_at) + ", not answered yet"), "sent");
    } else if (a) {
      if (a.answer) add(el("p", "road-answer", "Conductor answered: " + a.answer.text), "answer");
      add(act(a.kind === "add" ? "Add to queue" : "Ask the conductor to check and close",
              "road-go", "go", function () { planRow(e); }), "go");
    }
    e.act.replaceChildren.apply(e.act, nodes);
  }
  /* a paint the reader asked for: SPEC-0636's scroll correction, and the focus stays in the row
     or goes to `to` (the preview or the message) */
  function repaintAct(e, to) {
    var active = doc.activeElement;
    var held = active && e.act.contains(active) ? active.nwKey : null;
    var anchor = roadAnchor(null);
    var before = anchor && anchor.button.getBoundingClientRect().top;
    paintAct(e);
    if (anchor && env.scrollBy) {
      var after = anchor.button.getBoundingClientRect().top;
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
        rd.plans += 1;
        e.preview = { kind: kind, res: r.body, n: rd.plans };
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
    if (r.status === 200) {
      var done = pre.kind === "add" ? "Added to queue as " + r.body.campaign : "Request sent to the conductor";
      e.msg = r.body.mail_error
        ? { cls: "warn", text: done + ". The mail reported an error: " + r.body.mail_error }
        : { cls: "ok", text: done };
    } else {
      e.msg = { cls: "err", text: refusalText(r) +
                (r.status === 0 || r.status >= 500 ? " It may have been applied: check the row." : "") };
    }
    repaintAct(e, "msg");
    loadRoad("rev");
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

  var dv = { act: newAct(), park: null, cardSig: null, cid: null, doc: null, gen: 0, loading: null, open: {}, raw: false, sel: null, round: null, identSig: null, runSig: null, notesSig: null,
             stack: [], listTop: 0,                    /* SPEC-0658: what is open in the pane, the top last */
             timer: null, updated: null,               /* SPEC-0617 */
             tail: { ctrl: null, run: null, lines: [], ended: false, gen: 0, retry: null, note: "" } };

  function routeCid() {
    var m = /^#\/c\/([^&]+)$/.exec(String(env.location.hash || ""));
    if (!m) return null;
    try { return decodeURIComponent(m[1]); } catch (e) { return null; }
  }

  function showViews(cid) {
    var main = $("main"), drill = $("drill"), road = $("road"), agg = $("agg");
    if (main) main.classList.toggle("hidden", !!cid || rd.open || ag.filters !== null);
    if (agg) agg.classList.toggle("hidden", ag.filters === null);
    if (drill) drill.classList.toggle("hidden", !cid);
    if (road) road.classList.toggle("hidden", !rd.open);
  }
  function route() {
    routeRoad();
    routeAgg();
    var cid = routeCid();
    showViews(cid);
    if (cid === dv.cid) return;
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
      setText("drill-updated", "updated " + dv.updated);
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

  function renderDrill() {
    var d = dv.doc;
    var s0 = d.state;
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
     el("span", "muted", (g.personas || []).join(", "))].forEach(function (n) { if (n) head.appendChild(n); });
    item.appendChild(head);
    item.appendChild(remembered("park:" + g.key, "finding-more", "details",
      [el("div", "park-text", g.detail), el("div", "park-text muted", (g.files || []).join("\n"))]));
    return item;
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
    var sig = JSON.stringify([h, s, a.open ? "" : ageText, d.flow_medians, a.open, a.busy, a.msg, a.confirm]);
    if (sig === dv.cardSig) return;
    dv.cardSig = sig;
    var n = [el("p", "park-title", s.title || s.label || d.campaign), el("p", "park-cause", parkCause(s.park, h))];
    n.push(el("p", "park-move" + (h.waits_on === "you" ? " is-you" : ""), moveText(h, ageText)));
    if (h.hold) n.push(el("p", "park-hold", h.hold));
    if (h.word) n.push(quote("The steward's last word", "word", h.word.text));
    else if (h.decision) n.push(quote("The conductor's last note", "word", h.decision.text));
    var scored = h.rounds.filter(function (r) { return num(r.score) !== null && num(r.pass_score) !== null; });
    if (scored.length) n.push(scoreStrip(scored));
    var side = [actionArea(s, h), costBar(s, d.flow, d.flow_medians)];
    if (num(h.estimated_usd) > 0) side.push(el("p", "muted", "Runs with no recorded cost add an estimated " + formatUsd(h.estimated_usd) + "."));
    if (s.park.detail) n.push(remembered("park-text", "park-full", "Full park text", [el("div", "park-text", s.park.detail)]));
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
    if (h.waits_on === "you") return "Waiting on you" + since + ". The conductor chose to leave it parked, so nothing moves until you act.";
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
      form.appendChild(submit("Preview", planAct));
    } else {
      form.appendChild(field("textarea", "Message to the conductor", a.text, function (v) { a.text = v; }));
      form.appendChild(submit("Send", applyAct));
    }
    box.appendChild(form);
    return box;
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
    return first && (first.item.type === "ident" || first.item.type === "notes") ? first.item.name : null;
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

  function artifactsOk(a) { return !!(a && !isErr(a) && Array.isArray(a.loops)); }

  /* why a null part is null */
  function missing(lp, kind) {
    var bad = (lp.unreadable || []).some(function (n) { return n.indexOf(kind + "-") === 0; });
    return bad ? "unreadable" : "not recorded";
  }

  function known(v) { return v === null || v === undefined ? "not recorded" : String(v); }

  function loopPanel(lp, gaps) {
    var p = lp.packet, c = lp.collation;
    var out = [el("h3", "", "Loop " + lp.loop + " dataflow")];
    function line(text, cls) { out.push(el("p", cls || "", text)); }
    (gaps || []).forEach(function (g) {
      line("ledger incomplete, a follow-up, verdict or reuse may be missing: " + g, "msg err");
    });
    if (lp.overwritten) line("overwritten: this loop number was reused, only the latest files are shown", "msg err");
    if (c && c.status === "failed") line("collation failed: every finding stayed in scope", "msg err");
    if (c && c.status === "skipped") line("collation skipped: there was no finding", "muted");
    (lp.unreadable || []).forEach(function (n) { line(n + " unreadable", "msg err"); });
    if (p) {
      line("Packet: mode " + known(p.mode) + " · prior findings open " + p.prior.open + " · fixed " +
           p.prior.fixed + " · waived " + p.prior.waived);
      line(p.covered === null ? "Coverage: not recorded" : "Coverage: covered " + p.covered +
           " · partial " + p.partial + " · none " + p.none + " · total " + p.acs.length);
    } else line("Packet: " + missing(lp, "packet"));
    line(c ? "Findings: raised " + c.raised + " · merged " + c.merged + " · in " + c.in_scope +
             " · out " + c.out_of_scope : "Findings: " + missing(lp, "findings"));
    line("counts cover the findings given to the collator; findings demoted to advisory are not included", "muted");
    out.push(el("h3", "", "Reviewers"));
    if (!lp.reviewers.length) line("none recorded", "muted");
    lp.reviewers.forEach(function (r) {
      out.push(row(r.persona, "verdict " + known(r.verdict) + " · score " + known(r.score) +
                   " · findings " + known(r.findings) + " · in " + known(r.in_scope) +
                   " · out " + known(r.out_of_scope)));
    });
    out.push(el("h3", "", "Out of scope"));
    if (!c) line(missing(lp, "findings"), "muted");
    else if (!c.out.length) line("none", "muted");
    else c.out.forEach(function (o) {
      line(o.title + " (" + o.persona + ") · " + (o.idea_id || "follow-up not filed"), "art-out");
    });
    out.push(el("h3", "", "Acceptance criteria"));
    if (!p) line(missing(lp, "packet"), "muted");
    else if (!p.acs.length) line("none", "muted");
    else p.acs.forEach(function (ac) { line(ac.id + ": " + known(ac.coverage), "art-ac"); });
    var panel = el("div", "loop-panel");
    out.forEach(function (n) { panel.appendChild(n); });
    return panel;
  }

  /* ---- the identity line, rounds and dataflow drawing (SPEC-0648) ---- */

  function toggleIdent(name) {
    if (openName() === name) return clearItems();
    openOutside({ type: name === "notes" ? "notes" : "ident", name: name }, "ident-" + name);
  }

  function identButton(name, cls, tip, label, kids) {
    var b = keyed("ident-" + name, button("", "ident-btn " + cls, function () { toggleIdent(name); }));
    b.setAttribute("data-k", "ident-" + name);
    b.setAttribute("title", tip);
    b.setAttribute("aria-label", label);
    b.setAttribute("aria-expanded", openName() === name ? "true" : "false");
    kids.forEach(function (k) { b.appendChild(k); });
    return b;
  }

  function renderIdent(i) {
    var sig = JSON.stringify([i, openName()]);
    if (sig === dv.identSig) return;
    dv.identSig = sig;
    var gauge = [el("span", "", (i.near ? "▲ " : "") + i.cost)];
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
    var title = el("span", "ident-title", i.title);
    title.setAttribute("title", i.title);
    putKeepingFocus("drill-ident", [el("strong", "ident-label", i.label), title, el("span", "ident-state", i.state),
      identButton("time", "ident-time", i.timeText, "Total time " + i.wall + "; time per stage", [el("span", "", i.wall)]),
      identButton("cost", "ident-cost", i.costDetail, "Cost " + i.cost + "; cost, cap and typical cost", gauge)]
      .concat(i.gaps.length ? [identButton("gaps", "ident-gaps msg err", "ledger incomplete: " + i.gaps.join("; "),
                                           "ledger incomplete; the gaps", [el("span", "", "ledger incomplete")])] : []));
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

  function pickRound(n, newest) {
    dv.round = n === newest ? null : n;       /* picking the newest resumes following */
    renderRun();
    renderChart();
  }

  function renderRounds(m) {
    var nodes = m.rounds.map(function (r) {
      var b = keyed("round:" + r.n, button(r.mark ? r.n + " " + r.mark : r.n, "tl-toggle run-round",
                                           function () { pickRound(r.n, m.newest); }));
      b.setAttribute("data-k", "round:" + r.n);
      b.setAttribute("aria-label", "round " + r.n + (r.mark === "↩" ? ", sent back" : r.mark ? ", passed review" : ""));
      b.setAttribute("aria-pressed", r.n === m.round ? "true" : "false");
      return b;
    });
    if (nodes.length) nodes.unshift(el("span", "muted", "Round"));
    putKeepingFocus("drill-rounds", nodes);
  }

  /* redrawn only when what it shows changes; the scroll position and the focus are kept */
  function renderRun() {
    var d = dv.doc;
    if (!d || !$("drill-draw")) return;
    var m = runLib.runModel(d, dv.round);
    renderIdent(m.identity);
    renderNotes(m);
    var host = $("drill-draw");
    var tall = Math.round(Math.max(292, Math.min(400, 0.43 * (env.innerHeight ? env.innerHeight() : 0))));
    var width = host.clientWidth || 0;
    var sig = JSON.stringify([m.ok, m.rounds, m.round, m.boxes, m.back, m.letThrough, m.regate, width, tall, dv.sel],
                             function (k, v) { return k === "runs" && Array.isArray(this.lines) ? undefined : v; });
                             /* a box's runs are not drawn */
    if (sig === dv.runSig) return;
    dv.runSig = sig;
    renderRounds(m);
    if (!m.ok) {
      put("drill-draw", [el("p", "muted", "flow not available")]);
      return;
    }
    var left = host.scrollLeft || 0;
    var active = doc.activeElement;
    var key = active && active.nwKey !== undefined && host.contains(active) ? active.nwKey : null;
    hideTip();                  /* a removed box gets no `mouseleave` */
    put("drill-draw", [runLib.drawFlow(doc, m, { width: width, height: tall, selected: dv.sel, watch: watch,
                                                  onBox: selectBox, onMark: openMark,
                                                  onMore: function (b) { openReviewer(b, "more:" + b.persona); } })]);
    host.scrollLeft = left;
    var again = key === null ? null : findKey(host, key);
    if (again) again.focus({ preventScroll: true });
    highlight();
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

  function paneHeight() {
    return Math.round(Math.max(280, Math.min(360, 0.4 * (env.innerHeight ? env.innerHeight() : 0))));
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

  function renderChart() {
    var d = dv.doc, host = $("drill-chart");
    if (!d || !host) return;
    var m = panelsLib.chartModel(d);
    var round = m.ok ? runLib.runModel(d, dv.round).round : null;
    var thin = narrow();
    var width = Math.max(thin ? 900 : 0, host.clientWidth || 0);
    var height = Math.max(thin ? 300 : 0, paneHeight() - 44);
    var sig = JSON.stringify([m.ok, m.bars, m.bands, m.diamonds, round, width, height]);
    if (sig === dv.chartSig) return;
    dv.chartSig = sig;
    hideTip();
    if (!m.ok) { put("drill-chart", [el("p", "muted", "time not available")]); return; }
    if (!m.bars.length) { put("drill-chart", [el("p", "muted", "no time recorded yet")]); return; }
    var left = host.scrollLeft || 0;
    putKeepingFocus("drill-chart", [panelsLib.drawChart(doc, m, { width: width, height: height, round: round,
      watch: watch, onBand: function (n) { pickRound(n, runLib.runModel(dv.doc, null).newest); },
      onOpen: openChart })]);
    host.scrollLeft = left;
  }

  function openChart(key) {
    var bar = panelsLib.chartModel(dv.doc).bars.filter(function (b) { return b.key === key; })[0];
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
    return (list || []).map(function (p) { return String(p).replace(/_/g, " "); }).join(", ");
  }

  function sevMark(kind) {
    var m = el("span", "pane-sev is-" + kind);
    m.setAttribute("aria-hidden", "true");
    return m;
  }

  function paneRow(r, rounds) {
    var b = keyed("f:" + r.key, button("", "pane-row", function () {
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
      body.appendChild(el("h3", "pane-group", g.title + " " + g.rows.length));
      g.rows.forEach(function (r) { body.appendChild(paneRow(r, m.rounds)); });
    });
    return [head, body];
  }

  function itemLine(out, text, cls) { out.push(el("p", cls || "", text)); }

  function waiveLine(r) {
    return "Waived" + (r.waivedBy ? " by the " + r.waivedBy : "") + ": " + (r.reason || "no reason recorded");
  }

  function findingItem(r, rounds) {
    var out = [];
    if (r.group === "waived") itemLine(out, waiveLine(r), "park-text pane-waive");
    var head = el("p", "pane-sevline");
    head.appendChild(sevMark(r.kind));
    head.appendChild(el("span", "", r.severity.replace(/_/g, " ")));
    out.push(head);
    out.push(el("h3", "", r.title));
    itemLine(out, "Rounds " + (r.loops.join(", ") || "not recorded") + " · status " + (r.status || "not recorded") +
             (r.personas.length ? " · " + personasText(r.personas) : ""), "muted");
    itemLine(out, r.detail || "No detail recorded.", "park-text");
    if (r.files.length) itemLine(out, r.files.join("\n"), "park-text muted");
    return out;
  }

  /* "\u2014" is the endpoint's word for no verdict */
  function verdictOf(r) { return r.verdict_status === "\u2014" ? null : r.verdict_status; }

  /* a run's row, a button that opens the run */
  function runButton(r, name) {
    var b = keyed("run:" + r.run, button("", "pane-row pane-run", function () {
      openInside({ type: "run", id: r.run }, "run:" + r.run);
    }));
    b.setAttribute("data-k", "run:" + r.run);
    b.appendChild(el("span", "k", name));
    b.appendChild(el("span", "v", [name === String(r.run) ? r.persona : null, r.status, verdictOf(r),
      typeof r.duration_s === "number" ? flowLib.duration(r.duration_s) : null,
      typeof r.cost_usd === "number" ? formatUsd(r.cost_usd) : null].filter(Boolean).join(" · ") || "not recorded"));
    return b;
  }

  function itemRuns(out, runs) {
    out.push(el("h3", "", "Runs"));
    if (!runs.length) itemLine(out, "none", "muted");
    runs.forEach(function (r) { out.push(runButton(r, String(r.persona || r.run))); });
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
    out.push(el("h3", "", "Live output" + (run ? " · " + run + " · " + (r && r.persona || "persona not recorded") : "")));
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
    [["persona", r.persona], ["status", r.status], ["verdict status", verdictOf(r)],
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

  function itemChecks(out, gates) {
    out.push(el("h3", "", "Gate checks"));
    var checks = [];
    gates.forEach(function (g) { checks = checks.concat(g.checks || []); });
    if (!checks.length) itemLine(out, "none", "muted");
    checks.forEach(function (c) {
      out.push(row(c.name, c.result + (typeof c.seconds === "number" ? " · " + flowLib.duration(c.seconds) : "")));
    });
  }

  function barItem(d, b, entry) {
    var out = [el("h3", "", b.stage + ", round " + b.round)];
    itemLine(out, b.from + " to " + b.to + " · " + b.duration + (b.timedOut ? " · timed out" : ""), "muted");
    if (b.personas.length) itemLine(out, personasText(b.personas), "muted");
    itemLive(out, d, entry, b.open && !b.parked);
    if (b.parked) {
      itemLine(out, "Park reason: " + (b.park && b.park.reason || "not recorded"));
      if (b.park && b.park.detail) itemLine(out, b.park.detail, "park-text");
    }
    itemRuns(out, b.runs);
    if (b.gates.length) itemChecks(out, b.gates);
    return out;
  }

  function decisionItem(x) {
    var out = [el("h3", "", "Decision: " + x.kind)];
    itemLine(out, x.time + " · " + x.kind + " · " + (x.by || "not recorded"), "muted");
    itemLine(out, x.text || "No text recorded.", "park-text");
    return out;
  }

  /* what SPEC-0648 section 6 listed under the drawing, or the box as drawn and its runs */
  function boxItem(d, m, b, pane, entry) {
    function rows(keys) {
      var all = [];
      pane.groups.forEach(function (g) { all = all.concat(g.rows); });
      return all.filter(function (r) { return keys(r); });
    }
    function findings(out, found, reasons) {
      if (!found.length) itemLine(out, "none", "muted");
      found.forEach(function (r) {
        var line = button(r.title, "pane-row", function () { openInside({ type: "finding", key: r.key }, "f:" + r.key); });
        line.setAttribute("data-k", "f:" + r.key);
        watch(line, "f:" + r.key);
        out.push(keyed("f:" + r.key, line));
        if (reasons) itemLine(out, waiveLine(r), "park-text muted");
      });
    }
    var title = b.name || b.title;
    var out = [el("h3", "", title + (m.round === null ? "" : ", round " + m.round))];
    itemLine(out, b.lines.filter(Boolean).join(" · "), "muted");
    if (b.about) itemLine(out, b.about, "step-about");
    itemLive(out, d, entry, b.now);
    if (b.persona || b.id === "packet" || b.id === "collator") {
      if (b.persona) {
        var keys = b.marks.map(function (x) { return x.key; });
        findings(out, rows(function (r) { return keys.indexOf(r.key) >= 0; }));
      }
      if (m.entry) out.push(loopPanel(m.entry, d.artifacts.gaps));
      else itemLine(out, "artifacts " + m.why, "muted art-none");
      itemRuns(out, b.runs);
      itemCost(out, d, b);
      return out;
    }
    itemRuns(out, b.runs);
    itemCost(out, d, b);
    if (b.id === "gates") itemChecks(out, m.checks);
    if (b.id === "spec_review") {
      out.push(el("h3", "", "Findings"));
      var spec = (d.flow.findings || []).filter(function (f) { return f.node === "spec_review"; })
        .map(function (f) { return f.key; });
      findings(out, rows(function (r) { return spec.indexOf(r.key) >= 0; }));
    }
    if (b.id === "review_triage") {
      out.push(el("h3", "", "Waived"));
      findings(out, rows(function (r) { return r.group === "waived" && Math.max.apply(null, r.loops) === m.round; }), true);
    }
    return out;
  }

  /* an open item's nodes, or null when it is no longer there */
  function itemNodes(d, pane, entry) {
    var it = entry.item;
    if (it.type === "finding") {
      var hit = null;
      pane.groups.forEach(function (g) { g.rows.forEach(function (r) { if (r.key === it.key) hit = r; }); });
      return hit ? findingItem(hit, pane.rounds) : null;
    }
    if (it.type === "box") {
      var m = runLib.runModel(d, it.round);
      /* opened before the first round: that round's boxes are the same ones */
      var same = m.ok && (it.round === null ? !m.rounds.length || m.round === m.rounds[0].n : m.round === it.round);
      if (it.round === null && m.ok && m.rounds.length) {
        m = runLib.runModel(d, m.rounds[0].n);
        same = true;
      }
      var b = same && m.boxes.filter(function (x) { return x.id === it.id; })[0];
      return b ? boxItem(d, m, b, pane, entry) : null;
    }
    if (it.type === "run") return runItem(d, it.id);
    if (it.type === "ident") return identItem(d, it.name);
    if (it.type === "notes") return notesItem(d);
    if (it.type === "all") return allItem(d);
    var chart = panelsLib.chartModel(d);
    var found = (it.type === "bar" ? chart.bars : chart.diamonds).filter(function (x) { return x.key === it.key; })[0];
    return found ? (it.type === "bar" ? barItem(d, found, entry) : decisionItem(found)) : null;
  }

  /* where the reader is, in whichever list or item is on screen */
  function keepScroll() {
    var s = paneScroll();
    if (!s) return;
    if (s.nwEntry) s.nwEntry.top = s.scrollTop || 0;
    else dv.listTop = s.scrollTop || 0;
  }

  function renderPane() {
    var d = dv.doc, host = $("drill-pane");
    if (!d || !host) return;
    keepScroll();
    var pane = panelsLib.paneModel(d);
    var entry = null, nodes = null;
    while (dv.stack.length && !nodes) {
      entry = dv.stack[dv.stack.length - 1];
      nodes = itemNodes(d, pane, entry);
      if (!nodes) dv.stack.pop();          /* it is gone: back one level */
    }
    if (!nodes) entry = null;
    /* redrawn only when what it says changes; the live output is no part of that */
    var sig = JSON.stringify([dv.stack.map(function (e) { return e.item; }),
      nodes ? nodes.map(function (n) { return n === tailEl ? "" : n.textContent; }) : pane]);
    if (sig === dv.paneSig) return;
    dv.paneSig = sig;
    keepTail();
    var hadTail = doc.activeElement === tailEl;          /* moving it blurs it */
    var scroll;
    if (entry) {
      var back = keyed("back", button(dv.stack.length > 1 ? "← Back" : "← Findings", "tl-toggle pane-back", closeItem));
      scroll = el("div", "pane-scroll");
      nodes.forEach(function (n) { scroll.appendChild(n); });
      scroll.nwEntry = entry;
      putKeepingFocus("drill-pane", [back, scroll]);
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

  function previewLines(key) {
    var d = dv.doc;
    if (key.indexOf("box:") === 0) {
      var m = runLib.runModel(d, dv.round);
      var bx = m.ok && m.boxes.filter(function (y) { return "box:" + y.id === key; })[0];
      if (!bx) return [];
      /* a box that opens nothing previews only what is drawn on it, which the round is not */
      var round = m.round === null || opensNothing(bx) ? "" : "round " + m.round;
      return [bx.name || bx.title, round].concat(bx.lines);
    }
    if (key.indexOf("f:") === 0) {
      var f = (d.flow && d.flow.findings || []).filter(function (x) { return "f:" + x.key === key; })[0];
      return f ? [f.title, String(f.severity || "unrated").replace(/_/g, " "), personasText(f.personas)] : [];
    }
    var chart = panelsLib.chartModel(d);
    var b = chart.bars.filter(function (x) { return x.key === key; })[0];
    if (b) {
      return [b.stage + ", round " + b.round, b.from + " to " + b.to + " · " + b.duration + (b.timedOut ? " · timed out" : ""),
              personasText(b.personas)];
    }
    var x = chart.diamonds.filter(function (y) { return y.key === key; })[0];
    return x ? [x.time + " · " + x.kind, x.text.split("\n")[0]] : [];
  }

  function showTip(node, key) {
    var tip = $("drill-tip");
    if (!tip || !dv.doc || narrow()) return;
    var lines = previewLines(key).filter(Boolean);
    if (!lines.length) return;
    put("drill-tip", lines.map(function (t) { return el("div", "", t); }));
    tip.classList.remove("hidden");
    if (!node.getBoundingClientRect) return;
    var at = node.getBoundingClientRect(), own = tip.getBoundingClientRect();
    var w = env.innerWidth ? env.innerWidth() : 0, h = env.innerHeight ? env.innerHeight() : 0;
    var top = at.bottom + 6;
    if (h && top + own.height > h) top = at.top - own.height - 6;
    tip.style.left = Math.max(4, w ? Math.min(at.left, w - own.width - 4) : at.left) + "px";   /* CSSOM */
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
    if (dv.cid) { dv.tail.run = dv.tail.ended ? dv.tail.run : null; loadDrill(); }
    loadRoad();
    st.visibleSince = env.now();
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
    if (env.listen) {
      env.listen("hashchange", route);
      env.listen("online", onOnline);
    }
    route();
    chrome();
    poll();
    armTick();
    if (env.live) openStream();
  }

  return { start: start, poll: poll, idle: function () { return st.inflight || Promise.resolve(); },
           liveMode: function () { return lv.mode; }, rev: function () { return st.rev; },
           route: route, drill: function () { return dv; } };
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
    innerHeight: function () { return window.innerHeight; },
    scrollBy: function (x, y) { window.scrollBy(x, y); },
    innerWidth: function () { return window.innerWidth; },
    onResize: function (fn) { window.addEventListener("resize", fn); },
    frame: function (fn) { window.requestAnimationFrame(fn); },
    live: typeof window.AbortController === "function" && typeof window.TextDecoder === "function",
    abort: function () { return new window.AbortController(); },
    listen: function (type, fn) { window.addEventListener(type, fn); },
    csrf: function () {
      var m = window.document.querySelector('meta[name="nw-csrf"]');
      return m ? m.getAttribute("content") : null;
    }
  });
  window.nwApp = app;
  app.start();
  if (/(^\?|&)selftest=1(&|$)/.test(window.location.search)) window.setTimeout(selftest, 4000);
} else {
  module.exports = { createApp: createApp, createSseParser: createSseParser, healthLevel: healthLevel, displayAge: displayAge, formatAge: formatAge, formatUsd: formatUsd, homeModel: homeModel,
    parkCause: parkCause, foldFailed: foldFailed, roundsCaption: roundsCaption,
    rowLabel: rowLabel, progressModel: progressModel };
}
