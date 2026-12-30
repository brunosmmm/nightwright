/* SPEC-0661: the one-screen home page (docs/design/home-page-mockup.html). The top of the file
   is the pure model of `nw.dashboard.v1`; `createHome` draws it with DOM APIs (no style
   attribute, no markup strings; computed geometry goes through the CSSOM). app.js owns the
   requests, the stream and the answer forms. */
(function () {
"use strict";

var N = typeof module !== "undefined" && module.exports ? require("./worknames.js") : window.nwNames;

var NAME = { spec: "Spec", build: "Build", tests: "Tests", review: "Review", close: "Close", delivered: "Done" };
var ORD = ["", "First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth"];
var PER = { spec_writer: "Spec writer", spec_reviewer: "Spec reviewer", implementer: "Implementer",
  review_marshal: "Review marshal", findings_collator: "Findings collator",
  conformance_reviewer: "Conformance", test_reviewer: "tests", adversarial_reviewer: "adversarial" };
var VERB = { SPEC_WRITING: "writing the spec", SPEC_REVIEW: "spec in review", IMPLEMENTING: "building",
  GATING: "testing", TRIAGING: "triage", REVIEWING: "in review", CLOSING: "closing", OPENING: "opening",
  DIVERGENCE_TRIAGE: "triage", QUEUED: "queued" };
var SW = { QUEUED: "queued", OPENING: "opened", SPEC_WRITING: "spec writing", SPEC_REVIEW: "spec review",
  IMPLEMENTING: "build", GATING: "tests", TRIAGING: "triage", REVIEWING: "review", CLOSING: "close",
  PARKED: "parked", WAITING: "waiting", DIVERGENCE_TRIAGE: "triage" };
var SVG_NS = "http://www.w3.org/2000/svg";

function isErr(v) { return !!v && typeof v === "object" && !Array.isArray(v) && typeof v.error === "string"; }
function list(v) { return Array.isArray(v) ? v : []; }
function num(v) { return typeof v === "number" && isFinite(v) ? v : null; }
function cap(s) { s = String(s || ""); return s.charAt(0).toUpperCase() + s.slice(1); }
function usd(n) { return "$" + (num(n) || 0).toFixed(2); }
function capUsd(n) { return "$" + (Number.isInteger(n) ? n : n.toFixed(2)); }
function counted(n, word, many) { return n + " " + (n === 1 ? word : many || word + "s"); }

function dur(s) {
  if (num(s) === null) return "?";
  s = Math.max(0, s);
  if (s < 60) return Math.round(s) + "s";
  if (s < 3600) return Math.floor(s / 60) + "m";
  var m = Math.floor(s % 3600 / 60);
  return Math.floor(s / 3600) + "h" + (m ? " " + m + "m" : "");
}

/* the previews' headings spell the units out, as the mockup does */
function spelled(s) {
  if (num(s) === null || s < 60) return dur(s);
  var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60);
  return [h ? counted(h, "hour") : "", m ? counted(m, "minute") : ""].filter(Boolean).join(" ");
}

/* a timestamp as an age in seconds at `generated_at`; it advances in the browser from there */
function since(ts, genMs) {
  var t = Date.parse(ts);
  return isFinite(t) && isFinite(genMs) ? Math.max(0, (genMs - t) / 1000) : null;
}

function shortId(r) {
  var label = String(r.label || "");
  var red = /^(fixforward|revert):.*#(\d+)$/.exec(label);
  if (red) return red[1] + " #" + red[2];
  if (r.kind === "merge") return "merge";
  return r.spec_id || label || r.campaign || "-";
}

function titleOf(r) {
  if (r.kind === "fixforward") return "Repair the failing check on main";
  if (r.kind === "merge") return "Merge " + (r.merge_branch || String(r.label || "").replace(/^merge:/, ""));
  return r.spec_title || r.label || r.campaign || "-";
}

/* ---- trouble ---- */

/* SPEC-0861: nw's own code notices are for its developers; a missing flag is false */
var UPDATING = "nw is updating; new work starts shortly";
function develops(snap) { return !!snap && !!snap.health && snap.health.develops_nw === true; }
/* the runner is draining onto new nw code, which anyone else reads as an update */
function nwUpdating(snap) {
  var r = snap && snap.health && snap.health.runner;
  return !develops(snap) && !!r && !isErr(r) && !!r.draining && r.draining.reason === "code_changed";
}
/* SPEC-0971: a developer's pending restart onto new code, else null; `late` is the server's */
function pendingUpdate(snap) {
  var r = snap && snap.health && snap.health.runner;
  if (!develops(snap) || !r || isErr(r)) return null;
  var pending = (!!r.draining && r.draining.reason === "code_changed") || !!(r.runner_code && r.runner_code.stale);
  return pending ? { late: !!(r.update && r.update.late) } : null;
}

/* SPEC-0871: a `config.yaml` that does not load, and the settings that need a restart */
function configOf(snap) {
  var c = (snap && snap.health && snap.health.config) || {};
  return { error: c.load_error || null, restart: list(c.restart_required) };
}
function configNotes(snap) {
  var c = configOf(snap);
  return (c.error ? ["config.yaml does not load: " + c.error.message +
    ". The dashboard still uses the settings from before."] : [])
    .concat(c.restart.map(function (r) { return "Restart needed: " + r.key + ": " + r.how; }));
}

/* what the header's health line says of them */
function configWords(snap) {
  var c = configOf(snap);
  return (c.error ? ["settings not loaded"] : []).concat(c.restart.length ? ["restart needed"] : []);
}

/* SPEC-0875: what stopped, in plain words, for the headers, the strip and the runner card */
var WORDS = { conductor: "parked items not handled", steward: "project helper stopped",
  stale: "runner not responding",
  stopping: "runner stopping, no new work",
  temp: "not starting new work: temporary space is low" };
/* SPEC-0971: not one of `WORDS`, so the header does not wrap for it */
var UPDATE_PENDING = "update pending";
/* the runner card's fixed last words; `auth.py` is what makes them true */
var PHONE = "Phone access needs Tailscale. The dashboard has no password: away from where it runs, it " +
  "answers only devices on your Tailscale network, and Tailscale says who each one is. Install " +
  "Tailscale where nw runs and on the phone, then restart the dashboard.";
function stoppedStewards(health) {
  return list(health.stewards).filter(function (s) { return !s.pid && String(s.address).indexOf("steward") === 0; });
}

/* SPEC-0887: `health.temp` while low temporary space stops new work, else null */
function tempOf(snap) {
  var t = snap && snap.health && snap.health.temp;
  return t && !isErr(t) ? t : null;
}
function tempWords(snap) {
  var t = tempOf(snap);
  return t ? [WORDS.temp + " (" + t.free + ")"] : [];
}

/* the runner card's lines about it: the folder, what is largest and who uses it, what nw removed */
function tempLines(snap) {
  var t = tempOf(snap);
  if (!t) return [];
  function size(mb) { return mb >= 1024 ? (mb / 1024).toFixed(1) + " GB" : mb + " MB"; }
  var removed = t.removed;
  return ["Temporary space is low in " + t.path].concat(list(t.largest).slice(0, 5).map(function (r) {
    var folder = r.path.indexOf(t.path + "/") === 0 ? r.path.slice(t.path.length + 1) : r.path;
    return folder + " \u2014 " + size(r.mb) + " \u2014 " + r.who;
  }), removed ? ["nw removed " + removed.count + " of its own folders (" + size(removed.mb) + ")"] : []);
}

function errorList(snap) {
  var h = snap.health || {}, inbox = snap.inbox || {};
  return [h.runner, h.conductor, h.stewards, h.temp, develops(snap) ? h.herdr_watch : null, snap.totals, snap.slots, snap.gate_pools,
    snap.gate_slots, snap.spec_reviews, snap.main, snap.waits_today, snap.active, snap.needs_you, snap.conductor_handling,
    snap.waiting, snap.backlog, snap.delivered, snap.ordering, snap.usage, snap.dry, snap.tuning, inbox.escalations,
    inbox.parks].filter(isErr);
}

/* SPEC-0901: the Queued head's words for the projects whose queue ran dry; null without any */
function idleWords(rows) {
  var idle = list(rows);
  if (!idle.length) return null;
  function one(r) { return r.project + " since " + (N.hm(r.since) || "?"); }
  return { text: "Idle: " + one(idle[0]) + (idle.length > 1 ? " +" + (idle.length - 1) : ""),
           title: idle.map(one).join("\n") };
}

/* SPEC-0893: the status strip's usage fact: one part per window with a level. SPEC-0899: `as of`
 * stands after the last part of the backend whose report is old. */
function usageWords(entries) {
  var said = null, asOf = null, parts = [];
  function close() {
    if (asOf) parts[parts.length - 1] += ", " + asOf;
    asOf = null;
  }
  entries.forEach(function (e) {
    var name = "";
    if (e.backend !== said) { close(); name = (e.label || cap(e.backend)) + " "; }
    said = e.backend;
    asOf = asOf || e.as_of;
    parts.push(name + e.short);
  });
  close();
  return parts.join(" \u00b7 ");
}

function needsOf(snap, gone) {
  var inbox = snap.inbox || {};
  return list(inbox.escalations).filter(function (e) { return !(gone && gone[e.id]); })
    .map(function (e) { return { kind: "esc", key: "esc:" + e.id, e: e }; })
    .concat(list(inbox.parks).map(function (p) { return { kind: "park", key: "park:" + p.campaign, p: p }; }));
}

/* SPEC-0874: the top line's words for `health.conductor.absence`, else null */
function absenceWords(cond) {
  var a = cond && !isErr(cond) && cond.absence;
  if (!a || isErr(a) || !a.text) return null;
  var w = a.waiting || {};
  return a.text + " (" + (list(w.parks).length + (w.mail || 0) + list(w.answers).length) + " waiting)";
}

/* SPEC-0874: local HH:MM, with the date when it is not `genMs`'s day */
function untilClock(ms, genMs) {
  var t = new Date(ms), now = new Date(genMs);
  function two(n) { return (n < 10 ? "0" : "") + n; }
  var hm = two(t.getHours()) + ":" + two(t.getMinutes());
  return t.toDateString() === now.toDateString() ? hm
    : t.getFullYear() + "-" + two(t.getMonth() + 1) + "-" + two(t.getDate()) + " " + hm;
}

/* SPEC-0874: the top line's words for the stewards that have no follower, else null */
function stewardWords(snap) {
  var down = stoppedStewards(snap.health || {});
  if (!down.length) return null;
  if (!down.every(function (s) { return !!s.until; })) return WORDS.steward;
  var last = Math.max.apply(null, down.map(function (s) { return Date.parse(s.until); }));
  return "steward out of usage until " + untilClock(last, Date.parse(snap.generated_at) || Date.now());
}

/* `conn`: app.js's connection state; `needs`: how many need the human */
function troubleModel(snap, conn, needs) {
  if (!snap) {
    return { dot: "g", msg: conn === "denied" ? "no access" : conn === "error" ? "offline" : "loading",
             loading: conn !== "denied" && conn !== "error", lost: conn === "denied" ? "denied" :
             conn === "error" || conn === "stale" ? "offline" : null, dead: false, red: [] };
  }
  var h = snap.health || {}, runner = h.runner, cond = h.conductor;
  var lease = (runner && !isErr(runner) && runner.lease) || null;
  /* SPEC-0869: a runner that never ran is not started yet, which is no alarm */
  var notStarted = !!runner && !isErr(runner) && (!lease || !lease.held) && runner.ran === false;
  var dead = !notStarted && !!runner && !isErr(runner) && (!lease || !lease.held || !!lease.stale);
  var red = snap.main && !isErr(snap.main) ? list(snap.main.red) : [];
  var conductorDown = !!cond && !isErr(cond) && !cond.pid && num(cond.cursor_age_s) !== null;
  var conductorText = absenceWords(cond) || (conductorDown ? WORDS.conductor : null);
  var stewardText = stewardWords(snap);
  var errors = errorList(snap).length;
  if (needs === undefined) needs = needsOf(snap).length;
  var bad = [], warn = [];
  var staleLease = !!(lease && lease.held && lease.stale);
  if (dead) bad.push(staleLease ? WORDS.stale : "runner down");
  if (conductorText) bad.push(conductorText);
  /* SPEC-0686: every red waits for the re-check of a merged fix */
  var rechecking = red.length > 0 && red.every(function (r) { return !!r.recheck; });
  if (red.length && !rechecking) bad.push("main red");
  if (rechecking) warn.push("main re-checking");
  if (needs) warn.push(needs + " need you");
  /* SPEC-0816: parks as the shared header counts them (SPEC-0618) */
  var parks = list(snap.conductor_handling).length;
  if (parks) warn.push(parks + " parked");
  var updating = nwUpdating(snap), pending = pendingUpdate(snap);
  /* a drain onto new code is said by `UPDATING` or `UPDATE_PENDING` */
  if (runner && runner.draining && runner.draining.reason !== "code_changed") warn.push(WORDS.stopping);
  warn = warn.concat(tempWords(snap));                                     /* SPEC-0887 */
  if (pending) warn.push(UPDATE_PENDING);
  var quiet = pending && !pending.late ? 1 : 0;       /* SPEC-0971: said, but not a warning */
  if (errors) warn.push(counted(errors, "section") + " in error");
  warn = warn.concat(configWords(snap));
  var lost = conn === "stale" ? "stale" : conn === "error" ? "offline" : conn === "denied" ? "denied" : null;
  return { dot: lost ? "g" : bad.length ? "r" : warn.length > quiet ? "w" : notStarted || quiet ? "g" : "ok",
           msg: lost ? (lost === "denied" ? "no access" : lost)
             : (notStarted ? ["runner not started yet"] : []).concat(bad, warn, updating ? UPDATING : [])
               .join(", ") || "all good",
           lost: lost, loading: false, dead: dead, notStarted: notStarted,
           staleLease: staleLease,
           red: red, rechecking: rechecking, conductorDown: conductorDown, conductorText: conductorText, stewardText: stewardText, errors: errors };
}

/* ---- cards ---- */

/* SPEC-0794: a row's working and waiting time up to `generated_at`: its `wait_totals` plus the
   open stretch. Waiting leaves out parked time. null without totals. */
function timeSoFar(row, genMs) {
  var t = row.wait_totals;
  if (!t) return null;
  var work = num(t.work_s) || 0, causes = {}, limits = {}, labels = {}, open = row.wait_now;
  Object.keys(t.causes || {}).forEach(function (k) { causes[k] = num(t.causes[k]) || 0; });
  Object.keys(t.limits || {}).forEach(function (b) { limits[b] = num(t.limits[b]) || 0; });
  if (open) {
    var took = since(open.since, genMs) || 0;
    causes[open.cause] = (causes[open.cause] || 0) + took;
    if (open.cause === "usage_limit") {        /* SPEC-0872: under its backend, with its label */
      limits[open.detail] = (limits[open.detail] || 0) + took;
      labels[open.detail] = open.label;
    }
  } else if (row.work_since) work += since(row.work_since, genMs) || 0;
  var wait = Object.keys(causes).reduce(function (n, k) { return k === "parked" ? n : n + causes[k]; }, 0);
  return { work: work, wait: wait, causes: causes, limits: limits, labels: labels };
}

/* the percent of today's work and held-up time that was held up */
function heldShare(projects) {
  var work = 0, held = 0;
  list(projects).forEach(function (p) { work += num(p.work_s) || 0; held += num(p.held_s) || 0; });
  return work + held ? Math.round(held / (work + held) * 100) : 0;
}

/* SPEC-0816: why a row is parked, in one line: the latest note, else the detail, else the reason */
function parkLine(park, reason) {
  function first(s) {
    return String(s || "").split("\n").map(function (l) { return l.trim(); }).filter(Boolean)[0] || "";
  }
  var note = String((park.decision || {}).text || "").replace(/^decision [\w-]+ \([^)]*\): /, "");
  return first(note) || first(park.detail) || first(cap(String(reason || "parked").replace(/_/g, " ")));
}

/* SPEC-0862: the main machine's name, null with one machine (`gate_pools` is then absent) */
function mainName(snap) {
  var p = snap.gate_pools && !isErr(snap.gate_pools) ? snap.gate_pools : null;
  return p && p.local && p.local.name || null;
}
/* a stored place as shown: a worker's name, else the main machine's; null names none */
function placeName(place, main) { return place && place !== "local" ? place : main || null; }

/* what one row of the grid says; `kind` is "active", "waiting" or "conductor" */
function cardModel(row, kind, ctx) {
  ctx = ctx || {};
  var p = row.progress && !isErr(row.progress) ? row.progress : {};
  var att = list(p.attempts);
  var ended = att.filter(function (a) { return a.end; });
  var scored = ended.filter(function (a) { return num(a.score) !== null; });
  var flat = scored.length > 2 && scored[scored.length - 1].score <= scored[0].score;
  var left = num(p.fix_rounds_left);
  var at = p.at || null;
  var verb = VERB[row.state] || String(row.state || "").toLowerCase();
  var red = list(ctx.red).filter(function (r) { return r.project === row.project; })[0];
  var held = kind === "active" && !!red && at === "close" && red.fix_campaign !== row.campaign;
  var nth = att.length ? (ORD[att.length] || att.length + "th") + " attempt" : "";
  var short, long, parkText = null, parkDetail = null, waitText = null;
  if (kind === "waiting") {
    short = long = "Waiting";
    waitText = row.wait_text ? cap(row.wait_text) : "Waiting";
  } else if (kind === "conductor") {
    var park = row.park || {};
    short = long = (row.waits_for_text ? "Parked, waits for " + row.waits_for_text : "Parked, the conductor has it") +
      (park.overdue ? ", overdue" : "");
    parkText = parkLine(park, park.reason || p.park_reason);
    parkDetail = park.detail && park.detail !== parkText ? park.detail : null;
  } else {
    var head = row.state === "OPENING" ? "Opening" : row.state === "DIVERGENCE_TRIAGE" ? "Triage" : cap(verb);
    short = ctx.dead ? "Frozen: " + verb : held ? "Held, main is red" : head;
    long = ctx.dead ? "Frozen while " + verb.replace("spec in review", "the spec was in review") :
      held ? "Held, main is red" : nth ? nth + ", " + verb : head;
  }

  /* SPEC-0673: a step is named only on the evidence that it ran or passed; else nothing is said */
  var last = ended[ended.length - 1], why;
  var ran = list(p.ran), passed = p.tests_passed === true ? "The tests passed" : "";
  var known = !!row.progress && !isErr(row.progress);
  if (waitText) why = waitText;
  else if (held) why = "Merges wait for a green main";
  else if (at === "spec") why = row.state === "SPEC_REVIEW" ? "The first draft is written" : "The idea was just picked up";
  else if (at === "build") {
    why = !last ? (ran.indexOf("spec") >= 0 ? "The spec was accepted" : "") : last.end === "review" ?
      "Review scored " + last.score + " of " + (p.pass_score || 80) + ", " + last.to_fix + " to fix" :
      last.end === "tests" ? "The tests failed" : "The closing check failed";
  } else if (at === "tests") why = ran.indexOf("build") >= 0 ? "The build is ready" : "";
  else if (at === "review") why = passed;
  else if (at) {
    var tried = att[att.length - 1];
    why = ran.indexOf("review") >= 0 && tried && !tried.end && num(tried.score) !== null ?
      "Review passed with " + tried.score : passed;
  } else why = known && !ran.length ? "No step has run yet" : "";

  var n = ended.length;
  var words = n ? "Sent back " + (n === 1 ? "once" : n + " times") + (flat ? ", not getting better" : "") :
    att.length ? "Not sent back" : "";
  var rounds = left === null || !att.length ? "" : counted(left, "fix round") + " left";

  var a = row.activity || {}, hold = row.gate_hold || null;
  var live = kind === "active";
  var reviewers = list(row.reviews).filter(function (r) { return r.status === "running"; })
    .map(function (r) { return PER[r.persona] || r.persona; });
  var run = live && a.kind === "run" ? a : null;
  var pct = live && hold && hold.progress ? num(hold.progress.percent) : null;
  var where = hold ? placeName(hold.pool, ctx.main) : null;
  var who = live && reviewers.length > 1 ? reviewers.join(", ") : run ? PER[run.persona] || run.persona :
    live && hold ? "Checks" + (where ? ", " + where : "") :
    waitText ? waitText : "Between steps";
  var stateAge = since(row.state_since, ctx.genMs);
  var now = { who: who, run: null, pct: null, age: stateAge };
  if (run && num(run.timeout_s) && num(run.elapsed_s) !== null) now.run = { age: run.elapsed_s, of: run.timeout_s };
  else if (pct !== null) now.pct = Math.round(pct);

  return {
    key: "item:" + row.campaign, campaign: row.campaign, kind: kind, id: shortId(row), title: titleOf(row),
    identity: row.identity || null, forecast: row.forecast || null, time: timeSoFar(row, ctx.genMs),
    project: row.project || "", size: row.size || null, state: row.state, age: num(row.age_s),
    stateAge: stateAge, say: short, sayLong: long, why: why, held: held, frozen: !!ctx.dead && live,
    hold: kind === "conductor" ? null : row.hold || null,
    stages: list(p.stages), at: at, attempts: att, pass: p.pass_score || 80, backs: n,
    sentWords: words, rounds: rounds, left: left, now: now, waitText: waitText, parkText: parkText,
    parkDetail: parkDetail,
    model: run && run.model ? String(run.model).replace("claude-", "") +
      (run.effort ? ", " + run.effort + " effort" : "") + ", run " + run.run_id : null,
    cost: num(row.cost_usd) || 0, cap: num(row.cap_usd), runs: row.runs || 0,
    moves: list(row.moves).map(function (m) {
      return { age: since(m.ts, ctx.genMs), from: SW[m.from] || m.from, to: SW[m.to] || m.to };
    })
  };
}

/* one card a campaign (`active` and `waiting` keep theirs), oldest first in each; SPEC-0816:
   conductor-parked, then active, then waiting */
function cardsOf(snap, ctx) {
  var seen = {}, out = [];
  [["active", "active"], ["waiting", "waiting"], ["conductor_handling", "conductor"]].forEach(function (s) {
    list(snap[s[0]]).slice().sort(function (a, b) { return String(a.created_at).localeCompare(String(b.created_at)); })
      .forEach(function (r) {
        if (seen[r.campaign]) return;
        seen[r.campaign] = true;
        out.push(cardModel(r, s[1], ctx));
      });
  });
  function parked(c) { return c.kind === "conductor"; }
  return out.filter(parked).concat(out.filter(function (c) { return !parked(c); }));
}

/* SPEC-0692: the key of `identity.refs` that names the current row `it`: by campaign id, idea id,
   or spec id or label in the ref's project */
function refTo(refs, it, project) {
  var idea = (it.identity && it.identity.idea_id) || it.idea_id;
  return Object.keys(refs).filter(function (k) {
    var p = N.has((refs[k] || {}).project) ? refs[k].project : project;
    return k === it.campaign || k === idea ||
      ((!it.project || it.project === p) && (k === it.spec_id || k === it.label));
  })[0] || null;
}

/* what a queued row waits on: the ref's names, and its tag when its project is another */
function waitTarget(ref, fallback, project) {
  return { identity: ref, fallback: fallback,
           tag: N.has(ref.project) && ref.project !== project ? ref.project : null };
}

/* one kind a queued row: the ids are the keys of its `identity.refs`; a row without `identity`
   (an older server) is matched by the words of its `blocked_by` strings */
function queueWaits(snap, dead, notStarted) {
  var rows = snap.backlog && !isErr(snap.backlog) ? list(snap.backlog.rows) : [];
  rows = rows.slice().sort(function (a, b) { return a.position - b.position; });
  var inbox = snap.inbox || {};
  var yours = list(inbox.escalations).concat(list(snap.needs_you));
  var running = list(snap.active).concat(list(snap.waiting), list(snap.conductor_handling));
  var slots = snap.slots && !isErr(snap.slots) ? snap.slots : {};
  var free = Math.max(0, (num(slots.total) || 0) - (num(slots.busy) || 0));
  return rows.map(function (row) {
    var refs = row.identity ? row.identity.refs || {} : null;
    var tokens = {};
    if (!refs) list(row.blocked_by).forEach(function (s) {
      String(s).split(/[\s(),;'"`]+/).forEach(function (t) { tokens[t.replace(/[.:]+$/, "")] = true; });
    });
    function named(it) {
      if (!it.campaign && !it.spec_id) return false;
      if (refs) return !!refTo(refs, it, row.project);
      return !!(tokens[it.campaign] || tokens[it.idea_id] ||
        ((!it.project || it.project === row.project) && (tokens[it.spec_id] || tokens[it.label])));
    }
    var out = { key: "q:" + row.campaign, campaign: row.campaign, pos: row.position, id: shortId(row),
                title: titleOf(row), project: row.project, ageS: num(row.age_s), on: null, why: row.why,
                identity: row.identity || null, forecast: row.forecast || null, target: null,
                time: timeSoFar(row, Date.parse(snap.generated_at)) };
    var you = yours.filter(named)[0], run = running.filter(named)[0];
    var other = rows.filter(function (q) { return q !== row && named(q); })[0];
    var hit = you || run || other;
    if (hit) {
      out.kind = you ? "you" : run ? "run" : "queue";
      out.on = hit.campaign || null;
      out.onId = hit.label || hit.spec_id ? shortId(hit) : hit.id;
      if (refs) {
        out.target = waitTarget(refs[refTo(refs, hit, row.project)], out.onId, row.project);
        out.onId = N.workName(out.target.identity, out.onId);
      }
      out.say = you ? "waits for you" : out.onId;
    } else if (list(row.blocked_by).length || row.ready === false) {
      out.kind = "why";
      var first = refs ? Object.keys(refs)[0] : null;
      if (first) {
        out.target = waitTarget(refs[first], first, row.project);
        out.say = N.workName(out.target.identity, first);
      } else out.say = row.why || "blocked";
    } else if (row.project_cap) {
      out.kind = "why"; out.say = row.project + " has too much finished work to merge";
    } else if (free > 0) {
      free -= 1;
      out.kind = "next"; out.say = dead ? "runner stopped" : notStarted ? "runner not started" : "starts next";
    } else {
      out.kind = "slot"; out.say = "a free slot";
    }
    return out;
  });
}

/* a wait that reads `waits for <name>` */
function namesTarget(q) { return q.kind === "run" || q.kind === "queue" || (q.kind === "why" && !!q.target); }

function homeView(snap, opts) {
  opts = opts || {};
  var genMs = Date.parse(snap.generated_at);
  var needs = needsOf(snap, opts.gone);
  var trouble = troubleModel(snap, opts.conn, needs.length);
  var cards = cardsOf(snap, { genMs: genMs, dead: trouble.dead, red: trouble.red, main: mainName(snap) });
  var queue = queueWaits(snap, trouble.dead, trouble.notStarted);
  cards.forEach(function (c) { c.behind = queue.filter(function (q) { return q.on === c.campaign; }); });
  var delivered = list(snap.delivered);
  var totals = snap.totals && !isErr(snap.totals) ? snap.totals : {};
  var by = totals.finished_by_state || {};
  var done = Object.keys(by).length ? Object.keys(by).reduce(function (n, k) { return n + by[k]; }, 0) : delivered.length;
  var n = isErr(snap.active) ? "?" : list(snap.active).length;
  var waiting = cards.filter(function (c) { return c.kind === "waiting"; }).length;
  var parked = cards.filter(function (c) { return c.kind === "conductor"; }).length;
  var rest = (waiting ? " \u00b7 " + waiting + " waiting" : "") + (parked ? " \u00b7 " + parked + " parked" : "") +
    " \u00b7 " + (isErr(snap.backlog) ? "?" : queue.length) + " queued \u00b7 " +
    (isErr(snap.totals) ? "?" : done) + " delivered today";
  return { snap: snap, genMs: genMs, trouble: trouble, needs: needs, cards: cards, queue: queue,
           delivered: delivered, running: n + " running", rest: rest, totals: totals };
}

/* ---- layout (the mockup's render() and dock()) ---- */

/* the `k` sent back least (ties: cheapest) leave the grid; order is kept. SPEC-0816: a parked card
   never leaves */
function foldCalm(cards, k) {
  var calm = cards.filter(function (c) { return c.kind !== "conductor"; })
    .sort(function (a, b) { return a.backs - b.backs || a.cost - b.cost; }).slice(0, k);
  return [cards.filter(function (c) { return calm.indexOf(c) < 0; }), calm];
}

/* `head`: the pixels a card head that wraps adds to each card (SPEC-0692) */
function gridLayout(n, width, height, needsShown, alarmShown, head) {
  var extra = head || 0;
  var W = width - 28, G = 8, dockMin = 145;
  var H = height - 44 - 42 - (alarmShown ? 54 : 0) - 12 - (needsShown ? 82 : 0) - 10;
  var cols = n < 4 ? Math.max(1, n) : n === 4 ? 2 : n <= 6 ? 3 : n <= 12 ? 4 :
    Math.max(1, Math.min(6, Math.floor((W + G) / 238)));
  var rows = Math.ceil(n / cols) || 1, density, ch;
  function fit(x) { return rows * (x + extra + G) - G + dockMin <= H; }
  if ((cols <= 2 || W / cols > 590) && fit(162)) { density = "L"; ch = 162; }
  else if (fit(130)) { density = "M"; ch = 130; }
  else { density = "S"; ch = 106; }
  ch += extra;
  var shown = n, folded = 0;
  var most = Math.max(1, Math.floor((H - dockMin + G) / (ch + G)));
  if (rows > most) { rows = most; shown = Math.max(0, cols * most - 1); folded = n - shown; }
  var room = H - dockMin - rows * (ch + G);
  if (room > 100) ch += Math.min(density === "L" ? 40 : 22, Math.floor((room - 100) / rows));
  if (!n) { ch = 76; rows = 1; }
  return { cols: cols, rows: rows, density: density, cardHeight: ch, shown: shown, folded: folded,
           height: H, dockHeight: H - rows * (ch + G) + G };
}

function dockLayout(H, width, queued, delivered, phone) {
  var inner = H - 36, W = (width - 28) * 0.75, cols = phone ? 1 : W > 1300 ? 4 : 3, two = !!phone;
  if (!phone) {
    for (var k = 2; k <= cols; k++) {
      if (inner / Math.ceil((queued || 1) / k) >= 40) { cols = k; two = true; break; }
    }
  }
  var need = Math.ceil(queued / cols) || 1, min = two ? 40 : 21;
  var most = phone ? 99 : Math.max(1, Math.floor(inner / min)), rows = Math.min(need, most);
  var rowH = phone ? 48 : Math.min(two ? 64 : 32, Math.floor(inner / Math.max(rows, Math.min(5, most))));
  var shown = Math.min(queued, rows * cols);
  var done = Math.min(delivered, phone ? 99 : Math.max(0, Math.floor(inner / rowH)));
  return { cols: cols, two: two, rows: rows, rowH: rowH, queueShown: shown, queueMore: queued - shown,
           doneShown: done, doneMore: delivered - done };
}

/* ---- previews ---- */

/* SPEC-0673: how many rows end below a list's visible bottom; `bottoms` are offsets in its content */
function rowsBelow(bottoms, scrollTop, height) {
  return bottoms.filter(function (b) { return b - scrollTop > height + 1; }).length;
}

/* what the preview `key` shows, or `{gone: true}` when its item left the page */
function previewModel(key, view) {
  var i = key.indexOf(":");
  var kind = i < 0 ? key : key.slice(0, i), id = i < 0 ? "" : key.slice(i + 1);
  var snap = view.snap;
  function card(cid) { return view.cards.filter(function (c) { return c.campaign === cid; })[0]; }
  function behind(cid) { return view.queue.filter(function (q) { return q.on === cid; }); }
  if (kind === "item") {
    var c = card(id);
    if (!c) return { gone: true };
    var waits = c.kind !== "active";
    return { kind: kind, card: c, hold: c.hold, wait: waits ? c.waitText || c.parkText : null,
             now: waits ? null : c.now, model: waits ? null : c.model, moves: c.moves, behind: c.behind };
  }
  if (kind === "esc" || kind === "park") {
    var need = view.needs.filter(function (n) { return n.key === key; })[0];
    if (!need) return { gone: true };
    var item = need.e || need.p;
    var row = list(snap.needs_you).concat(list(snap.active))
      .filter(function (r) { return r.campaign === item.campaign; })[0] || null;
    return { kind: kind, need: need, row: row, card: row ? cardModel(row, "active", { genMs: view.genMs, main: mainName(view.snap) }) : null,
             behind: behind(item.campaign),
             age: row ? since(row.state_since, view.genMs) : since(item.created, view.genMs) };
  }
  if (kind === "q") {
    var q = view.queue.filter(function (x) { return x.key === key; })[0];
    if (!q) return { gone: true };
    return { kind: kind, q: q, total: view.queue.length, on: q.on ? card(q.on) || null : null,
             ahead: view.queue.filter(function (x) { return x.campaign === q.on; })[0] || null };
  }
  if (kind === "done") {
    var d = view.delivered.filter(function (x) { return x.campaign === id; })[0];
    return d ? { kind: kind, d: d } : { gone: true };
  }
  if (kind === "work") {                        /* SPEC-0870 */
    var w = snap.work;
    var entry = w && !isErr(w) ? list(w.suggestions).filter(function (e) { return e.key === id; })[0] : null;
    return entry ? { kind: kind, entry: entry } : { gone: true };
  }
  if (kind === "waits" && !snap.waits_today) return { gone: true };
  if (kind === "usage" && (isErr(snap.usage) || !list(snap.usage).length)) return { gone: true };
  if (kind === "order" && (!snap.ordering || isErr(snap.ordering))) return { gone: true };
  if (kind === "mine" && !(snap.backlog && list(snap.backlog.moves).length)) return { gone: true };
  return { kind: kind, arg: id };
}

/* ---- drawing ---- */

/* h: {doc, env, serverNow, forms(entry, auto), flash(), navigate(hash), retry(),
   suggest(id, form) -> Promise of {ok, error}, reorder(body) and tune(id, form) -> the same,
   refetch()} */
function createHome(h) {
  var doc = h.doc, env = h.env;
  var view = null, last = { conn: "none", gone: {}, sinceMs: null };
  /* `triggers`: the first page button of each preview key, `twins`: all of them, in page order */
  var triggers = {}, twins = {}, filling = false, pageTicks = [], pvTicks = [], ticks = pageTicks;
  var pv = { key: null, pinned: false, timer: null, quiet: false };
  /* SPEC-0799: per suggestion id: being answered, the refusal to show, answered and not yet gone
     from the document */
  var sug = { busy: {}, err: {}, done: {} };
  /* SPEC-0870: per entry key: being written, its refusal, handled and not yet gone, a confirm
     step, an add dialog; the last hidden row and the filed clean-ups */
  var work = { busy: {}, err: {}, done: {}, ask: {}, adding: {}, hidden: null, filed: [] };
  /* SPEC-0802: a move or undo being sent, the last refusal, and whether a row is being dragged */
  var reorder = { busy: false, error: null, dragging: false };

  function $(id) { return doc.getElementById(id); }
  function width() { return env.innerWidth ? env.innerWidth() : 1280; }
  function height() { return env.innerHeight ? env.innerHeight() : 720; }
  /* SPEC-0975: what the away line above the strip leaves of the window; its margins are 15 px */
  function below() {
    var away = $("h-away");
    return height() - (away && away.offsetHeight ? away.offsetHeight + 15 : 0);
  }
  function phone() { return width() <= 820; }

  function el(tag, cls, kids) {
    var e = doc.createElement(tag);
    if (cls) cls.split(" ").forEach(function (c) { if (c) e.classList.add(c); });
    add(e, kids);
    return e;
  }
  function add(e, kids) {
    if (kids === undefined || kids === null || kids === false) return e;
    (Array.isArray(kids) ? kids : [kids]).forEach(function (k) {
      if (k === null || k === undefined || k === false || k === "") return;
      e.appendChild(typeof k === "object" ? k : doc.createTextNode(String(k)));
    });
    return e;
  }
  function css(e, prop, value) { e.style.setProperty(prop, value); return e; }
  function walk(node, fn) {
    Array.prototype.forEach.call(node.children || [], function (c) {
      if (c.nodeType === 1) { fn(c); walk(c, fn); }
    });
  }

  /* a node whose content follows the clock: `fn` runs now and at every tick */
  function live(node, fn) { fn(node); ticks.push(function () { fn(node); }); return node; }
  function ageNow(base) {
    var d = h.serverNow() - (view ? view.genMs : NaN);
    return base + (isFinite(d) ? Math.max(0, d) / 1000 : 0);
  }
  function aged(cls, base, before, after, say) {
    return live(el("span", cls), function (n) {
      var t = (before || "") + (say || dur)(base === null ? null : ageNow(base)) + (after || "");
      if (n.textContent !== t) n.textContent = t;
    });
  }

  function gauge(pct, cls) {
    var fill = el("i");
    if (pct !== null) css(fill, "width", Math.max(pct ? 3 : 0, Math.min(100, pct)) + "%");
    return el("span", "gauge" + (cls ? " " + cls : ""), fill);
  }
  function nowGauge(now, cls) {
    if (now.run) {
      var g = gauge(0, cls);
      return live(g, function () {
        css(g.children[0], "width", Math.min(100, ageNow(now.run.age) / now.run.of * 100) + "%");
      });
    }
    return now.pct !== null ? gauge(now.pct, cls) : null;
  }
  function nowText(now, cls) {
    if (now.run) return aged(cls, now.run.age, "", " of " + dur(now.run.of));
    if (now.pct !== null) return el("span", cls, now.pct + "%");
    return aged(cls, now.age);
  }
  function costGauge(c, cls) { return c.cap ? gauge(c.cost / c.cap * 100, cls) : null; }
  function capText(c) { return c.cap === null ? "no cap" : "of " + capUsd(c.cap); }

  function steps(c, labelled) {
    var i = c.stages.indexOf(c.at);
    var out = el("span", "steps" + (labelled ? " lab" : ""));
    out.setAttribute("role", "img");
    out.setAttribute("aria-label", "At " + (NAME[c.at] || "the start"));
    c.stages.forEach(function (s, j) {
      var cls = j < i ? "d" : j === i ? "c" : "";
      if (j) out.appendChild(el("s", j <= i ? "d" : ""));
      out.appendChild(el("u", cls));
      if (labelled) out.appendChild(el("span", cls, NAME[s] || s));
    });
    return out;
  }

  function shape(tag, attrs, text) {
    var e = doc.createElementNS(SVG_NS, tag);
    Object.keys(attrs).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text !== undefined) e.textContent = text;
    return e;
  }

  /* one bar an attempt: height is the review score, the line the pass score */
  function bars(attempts, pass, o) {
    var tall = o.h, w = o.w, lab = !!o.lab, max = o.max || 9;
    var cut = attempts.length > max ? attempts.length - max + 1 : 0;
    var shown = attempts.slice(cut);
    if (!shown.length) return null;
    var gap = lab ? Math.max(4, 46 - w) : 4, y0 = lab ? 14 : 0, x = 0, parts = [];
    function rect(cls, rx, ry, rw, rh) {
      parts.push(shape("rect", { "class": cls, x: rx, y: ry, width: rw, height: rh, rx: 2 }));
    }
    function text(cls, tx, ty, t) {
      parts.push(shape("text", { "class": cls, x: tx, y: ty, "text-anchor": "middle" }, t));
    }
    if (cut) {
      if (lab) {
        rect("bar-cut", 0.7, y0 + 0.7, 52.6, tall - 1.4);
        text("bar-cut-text", 27, y0 + tall / 2 + 4, cut + " earlier");
        x = 72;
      }
    } else if (lab) x = 16;
    var x1 = x;
    shown.forEach(function (t) {
      var score = num(t.score);
      if (t.end && score !== null) {
        var bh = Math.max(3, tall * score / 100);
        rect("bar-back", x, y0, w, tall);
        rect("bar-sent", x, y0 + tall - bh, w, bh);
      } else if (t.end) rect("bar-failed", x + 0.5, y0 + 0.5, w - 1, tall - 1);
      else if (score !== null) rect("bar-passed", x, y0 + tall - tall * score / 100, w, tall * score / 100);
      else rect("bar-open", x + 1, y0 + 1, w - 2, tall - 2);
      if (lab) {
        text("bar-score", x + w / 2, y0 - 3, score !== null ? score : t.end ? "\u2717" : "");
        text("bar-note", x + w / 2, y0 + tall + 13, !t.end ? "now" : num(t.to_fix) !== null ?
             t.to_fix + " to fix" : t.end === "closing" ? "Close" : NAME[t.end] || "limit");
      }
      x += w + gap;
    });
    var end = x - gap;
    parts.push(shape("line", { "class": "bar-pass" + (lab ? " dashed" : ""), x1: x1, x2: end,
                               y1: y0 + tall * (1 - pass / 100), y2: y0 + tall * (1 - pass / 100) }));
    var svg = shape("svg", { "class": "bars", width: end + (lab ? 16 : 0), height: tall + (lab ? 28 : 0),
                             role: "img", "aria-label": attempts.filter(function (a) { return a.end; }).length + " sent back" });
    add(svg, parts);
    return svg;
  }

  /* ---- preview triggers and the preview ---- */

  function btn(cls, kids, fn) {
    var b = el("button", cls, kids);
    b.setAttribute("type", "button");
    if (fn) b.addEventListener("click", fn);
    return b;
  }

  function stopTimer() { if (pv.timer !== null) { env.clearTimeout(pv.timer); pv.timer = null; } }
  function later(fn) { stopTimer(); pv.timer = env.setTimeout(function () { pv.timer = null; fn(); }, 120); }

  /* a button that opens the preview `key`: hover or keyboard focus shows it, a click pins it */
  function trig(cls, key, kids) {
    var b = btn(cls, kids, function () { open(key, true); });
    b.setAttribute("data-pv", key);
    b.addEventListener("mouseenter", function () { if (!pv.pinned && !phone()) later(function () { open(key, false); }); });
    b.addEventListener("mouseleave", function () { if (!pv.pinned && !phone()) later(function () { close(false); }); });
    b.addEventListener("focus", function () {
      if (!pv.pinned && !pv.quiet && !phone() && (!b.matches || b.matches(":focus-visible"))) open(key, false);
    });
    if (!filling) {     /* a list preview's buttons go with it: never an anchor */
      if (!triggers[key]) triggers[key] = b;
      (twins[key] = twins[key] || []).push(b);
    }
    return b;
  }

  /* SPEC-0692: an element `fitDock` takes off the page is no anchor: the next twin is, if any */
  function unregister(node) {
    var key = node.getAttribute && node.getAttribute("data-pv");
    if (!key || !twins[key]) return;
    twins[key] = twins[key].filter(function (b) { return b !== node; });
    if (triggers[key] === node) triggers[key] = twins[key][0];
    if (!twins[key].length) { delete twins[key]; delete triggers[key]; }
  }

  /* SPEC-0973: the story page hides the home page and its entries */
  function covered() { return !!h.covered && h.covered(); }

  function mark(on) { var a = triggers[pv.key]; if (a) a.classList.toggle("on", on); }

  /* `linked` (SPEC-0848): opened from the address, so a question that is already closed says so */
  /* `at` (SPEC-0973): the story page's own button, to stand by instead of the home page's entry */
  function open(key, pinned, linked, at) {
    stopTimer();
    if (!view) return;
    if (at) {
      var rect = at.getBoundingClientRect();
      pv.at = { el: at, getBoundingClientRect: function () { return rect; },
                focus: function () { at.focus(); } };
    } else if (pv.shown === null || pv.shown === undefined) pv.at = null;
    var inside = pv.key !== null && $("h-pv").contains(doc.activeElement);
    mark(false);
    var anchor = triggers[key] ? key : pv.key || key;     /* a list entry keeps the list's anchor */
    pv.shown = key;
    pv.key = anchor;
    pv.pinned = !!pinned;
    fill(false, linked === true);
    if (pv.shown === null) return;
    mark(true);
    place();
    if (pinned || inside) {
      var first = null;
      walk($("h-pv"), function (n) { if (!first && (n.tagName || n.tag).toLowerCase() === "button") first = n; });
      if (first) first.focus({ preventScroll: true });
    }
  }

  function close(back) {
    stopTimer();
    if (pv.shown === null || pv.shown === undefined) return;
    var anchor = covered() ? pv.at : triggers[pv.key];
    mark(false);
    pv.at = null;
    if (String(pv.shown).indexOf("work:") === 0) {     /* an unconfirmed ask ends with its panel */
      var left = pv.shown.slice(5);
      if (work.ask[left] && !work.ask[left].busy) delete work.ask[left];
      delete work.adding[left];
    }
    pv.shown = pv.key = null;
    pv.pinned = false;
    pvTicks = [];
    $("h-pv").replaceChildren();
    $("h-pv").classList.remove("show");
    $("h-pv").classList.remove("pin");
    $("h-veil").classList.remove("show");
    if (back && anchor) { pv.quiet = true; anchor.focus(); pv.quiet = false; }
  }

  function place() {
    var box = $("h-pv"), a = covered() ? pv.at : triggers[pv.key];
    if (phone()) return;
    var w = box.offsetWidth || 400, hh = box.offsetHeight || 300, m = 8;
    if (!a) {       /* SPEC-0848: nothing on the page to stand by: the middle of the window */
      css(box, "left", Math.max(m, (width() - w) / 2) + "px");
      css(box, "top", Math.max(m, (height() - hh) / 2) + "px");
      return;
    }
    if (!a.getBoundingClientRect) return;
    var r = a.getBoundingClientRect();
    var x = r.left, y = r.bottom + 6, W = width(), H = height();
    if (y + hh > H - m) {
      if (r.top - hh - 6 >= m) y = r.top - hh - 6;
      else {
        y = Math.max(m, H - hh - m);
        x = r.right + 6 + w < W ? r.right + 6 : r.left - w - 6 > 0 ? r.left - w - 6 : W - w - m;
      }
    }
    css(box, "left", Math.max(m, Math.min(x, W - w - m)) + "px");
    css(box, "top", y + "px");
  }

  /* SPEC-0673: the line under a preview list; it keeps its height while the list overflows */
  function sayBelow(ls, line) {
    if (!ls.getBoundingClientRect) return;
    var scrolled = ls.scrollTop || 0;
    var top = ls.getBoundingClientRect().top - scrolled;
    var bottoms = Array.prototype.map.call(ls.children, function (b) { return b.getBoundingClientRect().bottom - top; });
    var k = rowsBelow(bottoms, scrolled, ls.clientHeight);
    line.textContent = k ? k + " more below, scroll to see " + (k === 1 ? "it" : "them") : "";
    line.classList.toggle("none", !rowsBelow(bottoms, 0, ls.clientHeight));
    line.classList.toggle("end", !k);
  }
  /* once the preview is shown (so it has a layout) and before it is placed */
  function sayAllBelow(box) {
    var ls = null;
    walk(box, function (n) {
      if (n.classList.contains("ls")) ls = n;
      else if (ls && n.classList.contains("ls-more")) sayBelow(ls, n);
    });
  }

  function tagOf(n) { return (n.tagName || n.tag).toLowerCase(); }
  /* the answer form a node is in: the auto preview draws several with the same labels */
  function escOf(n) {
    for (; n; n = n.parentNode) {
      var id = n.getAttribute ? n.getAttribute("data-esc") : null;
      if (id !== null) return id + " ";
    }
    return "";
  }
  function keyOf(n) { return escOf(n) + (n.nwKey || tagOf(n) + ":" + n.textContent); }

  /* (re)builds the open preview; `keep`: typed text, ticks, focus and scroll stay */
  function fill(keep, linked) {
    var box = $("h-pv");
    var held = null, opened = {}, scroll = box.scrollTop, listScroll = 0;
    var had = keep && box.textContent !== "";
    if (keep) {
      var a = doc.activeElement;
      if (a && a !== box && box.contains(a)) held = { key: keyOf(a), from: a.selectionStart, to: a.selectionEnd };
      walk(box, function (n) {
        if (tagOf(n) === "details") opened[escOf(n) + n.textContent] = !!n.open || n.getAttribute("open") !== null;
        if (n.classList.contains("ls") || n.classList.contains("sugs")) listScroll = n.scrollTop;
      });
    }
    var model = previewModel(pv.shown, view);
    /* SPEC-0870: a row just added leaves the list; its panel keeps saying so */
    if (model.gone && pv.shown.indexOf("work:") === 0 && work.adding[pv.shown.slice(5)])
      model = { kind: "work", entry: work.adding[pv.shown.slice(5)].entry };
    ticks = pvTicks = [];
    filling = true;
    var nodes = null;
    if (model.gone) {
      var id = pv.shown.slice(pv.shown.indexOf(":") + 1);
      var said = h.flash().filter(function (f) { return f.id === id; })[0];
      if (pv.shown.indexOf("esc:") === 0 && (had || said || linked)) {
        nodes = [el("p", said ? "msg " + said.cls : "msg", said ? said.text : "No longer applicable"), foot()];
      }
    } else nodes = DRAW[model.kind] ? DRAW[model.kind](model) : null;
    if (!nodes && had && pv.shown === "auto:") nodes = [el("p", "msg", "No longer applicable"), foot()];
    filling = false;
    ticks = pageTicks;
    if (!nodes) { close(false); return; }
    box.replaceChildren.apply(box, nodes.filter(Boolean));
    box.classList.add("show");
    box.classList.toggle("pin", pv.pinned);
    $("h-veil").classList.toggle("show", pv.pinned);
    if (keep) {
      walk(box, function (n) {
        if (tagOf(n) === "details" && opened[escOf(n) + n.textContent]) n.setAttribute("open", "");
        if (n.classList.contains("ls") || n.classList.contains("sugs")) n.scrollTop = listScroll;
        if (held && keyOf(n) === held.key) {
          n.focus({ preventScroll: true });
          if (n.setSelectionRange && typeof held.from === "number") n.setSelectionRange(held.from, held.to);
          held = null;
        }
      });
      box.scrollTop = scroll;
    }
    sayAllBelow(box);
  }

  function goto(hash) { return function () { close(false); h.navigate(hash); }; }
  function campaignLink(cid, label) {
    return cid ? btn("btn", label || "Open campaign page", goto("#/c/" + encodeURIComponent(cid))) : null;
  }
  function foot(main) {
    return el("div", "pv-end", [el("div", "hint", "Click to keep this open"),
      el("div", "foot", [main, btn("btn x", "Close", function () { close(true); })])]);
  }
  function tag(project) { return N.tagNode(doc, project, view.snap.project_slots); }
  /* the tag and name of one item; a row without `identity` (an older server) keeps its short id */
  /* `linked` (SPEC-0789): the name is outside any control, so its idea id is a link */
  function who(identity, id, cls, linked) {
    if (!identity) return [el("b", cls === undefined ? "nw1" : cls, id)];
    var name = N.nameNode(doc, identity, id, "b", linked);
    (cls === undefined ? "" : cls).split(" ").forEach(function (c) { if (c && c !== "nw1") name.classList.add(c); });
    return [tag(identity.project), name];
  }
  /* the plain project text a row without `identity` still shows */
  function plainProject(m, cls) { return m.identity ? null : el("span", cls, m.project || ""); }
  function waitNodes(q, long, linked) {
    if (q.kind === "slot") return [long ? "waits for a free slot" : "free slot"];
    if (q.kind === "you") return [long ? "waits for you" : q.identity ? "waits for you" : "you"];
    if (!namesTarget(q)) return [q.say];
    if (!q.target) return [long ? "waits for " + q.say : q.say];
    return ["waits for ", q.target.tag ? tag(q.target.tag) : null,
            N.nameNode(doc, q.target.identity, q.target.fallback, "span", linked)];
  }
  function headRow(identity, id, meta, right) {
    return el("div", "r sm hd", who(identity, id, "", true).concat([meta ? el("span", "mu", meta) : null,
      right ? add(el("span", "mu push"), right) : null]));
  }
  function h3(text, cls) { return el("h3", cls, text); }
  function h4(text) { return el("h4", "", text); }
  function behindNodes(rows) {
    if (!rows.length) return [];
    return [h4("Queued behind it")].concat(rows.map(function (q) {
      return el("div", "r sm hd", who(q.identity, q.id, undefined, true).concat([el("span", "el", q.title)]));
    }));
  }
  /* SPEC-0777: the hover's section; nothing when the forecast says neither */
  function landNodes(forecast, project) {
    var time = N.landsText(forecast), why = time ? null : N.noTimeText(forecast);
    if (!time && !why) return [];
    var changed = N.changedText(forecast.changed, view.genMs);
    var past = time ? N.pastText((view.snap.forecast || {}).accuracy, project) : null;
    return [h4("Expected to land"), time ? el("div", "", el("b", "", time)) : el("div", "mu", "No time yet: " + why),
            changed ? el("div", "sm mu", changed) : null, past ? el("div", "sm mu", past) : null];
  }
  /* SPEC-0794: the Working and Waiting bars, then one indented bar per cause. SPEC-0910: with a
     `period` the times are sums over items: items on average, and each cause its share */
  function timeBars(work, wait, causes, limits, labels, period) {
    var top = Math.max(work, wait, 1), rows = N.waitCauses(causes, limits, labels);
    var pct = N.shares(rows.map(function (c) { return c[1]; }));
    function said(s) { return !period ? N.waitDur(s) : s > 0 ? N.itemsWords(s, period) : "none"; }
    return kv([[el("span", "", "Working"), gauge(work / top * 100, "t wide"), el("b", "sm", said(work))],
               [el("span", "", "Waiting"), gauge(wait / top * 100, "wide held"), el("b", "sm", said(wait))]]
      .concat(rows.map(function (c, i) {
        return [el("span", "sm mu cause", c[0]), gauge(c[1] / top * 100, "wide held"),
                el("span", "sm mu", period ? N.shareText(c[1], pct[i]) : N.waitDur(c[1]))];
      })));
  }
  /* SPEC-0910: the seconds today's sums cover. An unchanged document answers 304, so `until` can
     be hours old: the server clock counts when it is later */
  function dayPeriod(w) {
    var end = Math.max(Date.parse(w.until), h.serverNow());
    return Math.max(60, (Math.floor(end / 60000) * 60000 - Date.parse(w.day_start)) / 1000);
  }
  function timeNodes(time) {
    if (!time) return [];
    var today = (view.snap.waits_today || {}).limit_labels || {};
    return [h4("Time so far"), timeBars(time.work, time.wait, time.causes, time.limits,
                                        Object.assign({}, today, time.labels))];
  }
  function costRow(c) {
    return el("div", "r", [el("b", "", usd(c.cost)), el("span", "g", costGauge(c, "wide")),
      el("span", "sm mu nw1", capText(c) + ", " + counted(c.runs, "run"))]);
  }
  function itemRow(c) {
    return [steps(c)].concat(who(c.identity, c.id, "sm nw1"), [el("span", "el sm grow", c.say),
      c.backs ? el("span", "rp nw1", "\u21a9 " + c.backs) : null]);
  }
  function outcome(d) {
    return d.state === "MERGED" || d.state === "HANDED_OFF" ? el("b", "gd", "\u2713") : el("b", "bd", "\u2717");
  }
  function kv(rows) { return el("div", "kv", [].concat.apply([], rows)); }

  function configRows() {                                                     /* SPEC-0871 */
    return configNotes(view.snap).map(function (text) { return el("div", "cfgnote", text); });
  }
  function runnerInfo() {
    var health = view.snap.health || {}, r = health.runner || {};
    return { health: health, runner: r, lease: (r && r.lease) || {},
             beat: since(r && r.last_heartbeat_at, view.genMs) };
  }
  /* SPEC-0686: the job that re-checks a merged fix, and how long it has run */
  function recheckLine(r) {
    var k = r.recheck, what = k.job === "sentinel" ? "sentinel" : "cadence job " + k.job;
    return k.started_at ?
      aged("", since(k.started_at, view.genMs), what + ", started ", " ago", spelled) :
      el("b", "", what + ", not started yet");
  }
  /* ---- SPEC-0846: main, per project ---- */

  function mainRows() {
    var m = view.snap.main;
    return m && !isErr(m) ? list(m.projects) : [];
  }
  function ageOf(ts) { return since(ts, view.genMs); }
  /* the strip's `main:` fact: the worst state by name; a tick only when every project passes */
  function mainFact() {
    function fact(cls, kids) { return trig("fact mfact" + (cls ? " " + cls : ""), "main:", kids); }
    function text(kids) { return el("span", "mtext", kids); }
    if (isErr(view.snap.main)) return fact("", text("main unavailable"));
    var rows = mainRows();
    var failing = rows.filter(function (r) { return r.state === "failing"; });
    var open = failing.filter(function (r) { return !r.recheck; });
    var named = open.length ? open : failing;
    var more = named.length > 1 ? ", +" + (named.length - 1) + " more" : "";
    if (open.length) return fact("bad", text([el("b", "", "\u25a0 main failing: " + open[0].project),
      aged("", ageOf(open[0].since), ", "), open[0].nobody ? ", nobody is working on it" : "", more]));
    if (failing.length) return fact("warn", text(el("b", "", "main re-checking: " + failing[0].project + more)));
    if (!rows.length) return fact("", text("main: no projects"));
    var passing = rows.filter(function (r) { return r.state === "passing"; }).length;
    if (passing === rows.length) {
      return fact("", [el("span", "gd", "\u2713"), text(" main: " + passing + " passing")]);
    }
    var checking = rows.filter(function (r) { return r.state === "checking"; }).length;
    var rest = rows.length - passing - checking;
    return fact("", text("main: " + passing + " passing" + (checking ? ", " + checking + " checking" : "")
      + (rest ? ", " + rest + " not checked" : "")));
  }
  /* what is being done about a failing main: the first that applies */
  function fixLine(r) {
    if (r.recheck) return recheckLine(r);
    var fix = view.cards.filter(function (c) { return c.campaign === r.fix_campaign; })[0];
    if (fix) {
      return el("div", "r hd", [steps(fix)].concat(fix.identity ? who(fix.identity, fix.id, undefined, true) : [],
        [el("b", "", fix.say), fix.backs ? el("span", "rp", "\u21a9 " + fix.backs) : null]));
    }
    if (r.fix_campaign) return el("b", "", r.fix_campaign);
    var asked = r.escalation ? "waiting for your answer: " + r.escalation : "";
    if (r.nobody) return el("div", "", "Nobody is working on it" + (asked ? "; " + asked : ""));   // SPEC-0856
    return el("div", "", asked || "no fix yet");
  }
  function heldText(r) {
    if (!r.held) return r.project + "'s merges are not held.";
    return "Only " + r.project + "'s merges are held. Fixes for this failure and docs-only merges still go through." +
      (r.untouched_may_merge ? " So does a change that does not touch the failing scheduled check's area." : "");
  }
  function mainRow(r) {
    var words, detail = [];
    function line(text) { return el("div", "mu", text); }
    if (r.state === "passing") {
      words = el("span", "gd", "passing");
      if (r.checked_at) detail = [aged("mu", ageOf(r.checked_at), "checked ", " ago")];
    } else if (r.state === "failing") {
      words = el("span", "bd", "failing");
      detail = [aged("mu", ageOf(r.since), "since "), fixLine(r), el("div", "", heldText(r))];
    } else if (r.state === "not_checked") {
      words = r.checked_at ? aged("", ageOf(r.checked_at), "not checked since ", " ago") : el("span", "", "not checked");
      if (r.reason) detail = [line(r.reason)];
    } else if (r.state === "not_set_up") {
      var bare = r.reason === "no tests";
      words = el("span", "", bare ? "not set up (no tests)" : "not set up");
      if (!bare && r.reason) detail = [line(r.reason)];
    } else {
      words = el("span", "", r.state === "never" ? "never checked" : "checking now");
      if (r.reason) detail = [line(r.reason)];
    }
    /* SPEC-0859: nw cannot sign in; `reason` already says so on a not_checked row */
    if (r.signin && r.state !== "not_checked") {
      detail.push(r.fetched_at ? aged("mu", ageOf(r.fetched_at), "main as fetched ", " ago") : line(r.signin));
    }
    return el("div", "mrow", [el("div", "mname", [view.snap.project_slots ? tag(r.project) : el("b", "", r.project), " ", words])].concat(detail));
  }

  /* ---- SPEC-0799: the queue order suggestions ---- */

  function suggestions() {
    var o = view.snap.ordering;
    return o && !isErr(o) ? list(o.suggestions).filter(function (s) { return !sug.done[s.id]; }) : [];
  }
  /* SPEC-0809: what the automatic mode changed, newest first */
  function changes() {
    var o = view.snap.ordering;
    return o && !isErr(o) ? list(o.changes).filter(function (c) { return !sug.done[c.id]; }) : [];
  }
  function orderWords() {
    var n = suggestions().length, m = changes().length;
    return [n ? counted(n, "order suggestion") : null, m ? m + " changed by nw" : null]
      .filter(Boolean).join(" · ");
  }
  /* a span around the trigger: `sayMore` removes a bare last button of the head */
  function orderHead() {
    if (isErr(view.snap.ordering)) return el("span", "order mu", "suggestions unavailable");
    var words = orderWords();
    return words ? el("span", "order", trig("", "order:", words)) : null;
  }
  function answer(id, form) {
    if (sug.busy[id]) return;
    sug.busy[id] = true;
    delete sug.err[id];
    draw();
    h.suggest(id, form).then(function (res) {
      delete sug.busy[id];
      if (res.ok) sug.done[id] = true;
      else sug.err[id] = res.error;
      draw();
      h.refetch();
    });
  }
  /* ---- SPEC-0870: suggested work ---- */

  function workEntries() {
    var w = view.snap.work;
    return w && !isErr(w) ? list(w.suggestions).filter(function (e) { return !work.done[e.key]; }) : [];
  }
  function builtRef(e) {
    var built = list(e.built_by);
    return built.filter(function (r) { return r.indexOf("-") >= 0; })[0] || built[0];
  }
  function workWhy(e) {
    var why;
    if (e.action === "close") why = ["Already built by " + builtRef(e)];
    else {
      why = list(e.reasons).filter(function (r) { return r.indexOf("size ") !== 0; });
      if (e.verdict === "partly_built") why.unshift("partly built");
      if (e.action === "cleanup" && e.evidence) why.push(e.evidence);
      if (!why.length) why = ["still wanted" + (e.created ? ", filed " + e.created : "")];
    }
    if (e.size_source) why.push("size " + e.size + (e.size_source === "estimate" ? " (estimate)" : ""));
    return why.join(" · ");
  }
  function workButtons(e) {
    var forms = e.action === "cleanup" ? [["cleanup", "File clean-up"]]
      : e.action === "work" ? [["add", "Add to queue"]]
      : e.idea_id ? [["close", "Close idea"]] : [];
    return forms.concat([["not_now", "Not now"], ["never", "Never"]]).map(function (f, i) {
      var b = btn(i === 0 && forms.length ? "btn pri" : "btn", f[1], function () { workDo(e, f[0]); });
      b.nwKey = "work:" + f[0] + ":" + e.key;
      if (work.busy[e.key] || (work.ask[e.key] && work.ask[e.key].busy)) b.setAttribute("disabled", "");
      return b;
    });
  }
  function workRow(e, i) {
    var ids = [e.idea_id, e.spec_id].filter(Boolean).join(" / ");
    var text = trig("wtext", "work:" + e.key, [el("span", "n", i + 1), el("span", "tx", [
      el("span", "whead", [tag((e.identity && e.identity.project) || e.project),
                           ids ? el("b", "nw1", ids) : null, el("span", "wtitle", e.title)]),
      el("span", "sm mu", workWhy(e))])]);
    return el("div", "wrow", [text, el("div", "wdo", workButtons(e)),
      e.action === "close" && !e.idea_id && e.note ? el("div", "sm mu wfull", e.note) : null,
      work.err[e.key] ? el("p", "msg err wfull", work.err[e.key]) : null]);
  }
  /* what stands below the list until the page is reloaded */
  function workNotes() {
    var out = work.filed.map(function (f) {
      return el("div", "wnote", [el("div", "", "Filed " + f.id)].concat(f.left.map(function (l) {
        return el("p", "msg err", l.id + " was not closed: " + l.error + ". Finish with: " + l.command);
      })));
    });
    if (work.hidden) {
      var undo = btn("btn", "Undo", workUndo);
      undo.nwKey = "work:undo";
      if (work.hidden.busy) undo.setAttribute("disabled", "");
      out.push(el("div", "wnote", [el("span", "", "Hidden: " + work.hidden.title + " · "), undo,
        work.hidden.err ? el("p", "msg err", work.hidden.err) : null]));
    }
    return out;
  }
  function workHead() {
    var n = view.queue.length ? workEntries().length : 0;
    return n ? el("span", "order", trig("", "list:work", counted(n, "work suggestion"))) : null;
  }
  function idleHead() {                       /* SPEC-0901 */
    var words = idleWords(view.snap.dry);
    if (!words) return null;
    var out = el("span", "order mu", words.text);
    out.setAttribute("title", words.title);
    return out;
  }
  function workDo(e, form) {
    var key = e.key;
    if (work.busy[key]) return;
    delete work.err[key];
    if (form === "add") return workAdd(e);
    if (form === "close" || form === "cleanup") return workAsk(e, form);
    work.busy[key] = true;
    draw();
    h.suggestWork(key, "both", form).then(function (res) {
      delete work.busy[key];
      if (res.ok) {
        work.done[key] = true;
        work.hidden = { key: key, title: e.title };
      } else work.err[key] = res.error;
      draw();
      h.refetch();
    });
  }
  /* the existing add dialog, in the row's panel: nothing is queued before its Confirm */
  function workAdd(e) {
    var key = e.key;
    var c = h.addControl(e, function (added) {
      if (added) work.done[key] = true;
      draw();
      h.refetch();
    }, function (busy) {                        /* the row's buttons wait with the dialog */
      if (!!work.busy[key] === busy) return;
      if (busy) work.busy[key] = true;
      else delete work.busy[key];
      draw();
    });
    work.adding[key] = { node: c.node, entry: e };
    open("work:" + key, true);
    c.start();
  }
  function workAsk(e, form) {
    var key = e.key, ask = work.ask[key] = { form: form, busy: true };
    open("work:" + key, true);
    h.suggestWork(key, "plan", form).then(function (res) {
      if (work.ask[key] !== ask) return;
      ask.busy = false;
      if (res.ok) ask.plan = res.body;
      else {
        delete work.ask[key];
        work.err[key] = res.error;
      }
      draw();
    });
    draw();
  }
  function workConfirm(key) {
    var ask = work.ask[key];
    if (!ask || ask.busy || !ask.plan) return;
    ask.busy = true;
    draw();
    h.suggestWork(key, "apply", ask.form, ask.plan.plan_token).then(function (res) {
      delete work.ask[key];
      if (res.ok) {
        work.done[key] = true;
        if (ask.form === "cleanup") work.filed.push({ id: res.body.idea_id, left: list(res.body.left) });
        if (pv.shown === "work:" + key) {
          if (ask.form === "cleanup" && view.queue.length) open("list:work", true);
          else close(false);
        }
      } else work.err[key] = res.error;
      draw();
      h.refetch();
    });
  }
  function workUndo() {
    var gone = work.hidden;
    if (!gone || gone.busy) return;
    gone.busy = true;
    delete gone.err;
    draw();
    h.suggestWork(gone.key, "both", "unhide").then(function (res) {
      gone.busy = false;
      if (res.ok) {
        delete work.done[gone.key];
        if (work.hidden === gone) work.hidden = null;
      } else gone.err = res.error;
      draw();
      h.refetch();
    });
  }
  function workConfirmBox(key) {
    var ask = work.ask[key];
    if (!ask) return null;
    if (!ask.plan) return el("div", "mu", "Checking…");
    var yes = btn("btn pri", "Confirm", function () { workConfirm(key); });
    var no = btn("btn", "Cancel", function () { delete work.ask[key]; draw(); });
    yes.nwKey = "work:confirm";
    no.nwKey = "work:cancel";
    if (ask.busy) [yes, no].forEach(function (b) { b.setAttribute("disabled", ""); });
    return el("div", "wask", [el("b", "", ask.plan.summary)].concat(
      list(ask.plan.effects).map(function (t) { return el("div", "sm", t); }),
      el("div", "r wdo", [yes, no])));
  }

  /* ---- SPEC-0802: the queue order set by hand ---- */

  function moves() {
    var b = view.snap.backlog;
    return b && !isErr(b) ? list(b.moves) : [];
  }
  function mineHead() {
    return [reorder.error ? el("span", "order bd", reorder.error) : null,
            moves().length ? el("span", "order", trig("", "mine:", "You changed the order")) : null];
  }
  function sendOrder(body) {
    if (reorder.busy) return;
    reorder.busy = true;
    reorder.error = null;
    draw();
    h.reorder(body).then(function (res) {
      reorder.busy = false;
      reorder.error = res.ok ? null : res.error;
      draw();
      h.refetch();
    });
  }
  function posOf(cid) {
    var q = view.queue.filter(function (x) { return x.campaign === cid; })[0];
    return q ? q.pos : 0;
  }
  function moveTo(cid, pos) {
    if (pos === posOf(cid)) return draw();
    var rest = view.queue.filter(function (q) { return q.campaign !== cid; });
    sendOrder({ form: "move", campaign: cid, before: pos <= rest.length ? rest[pos - 1].campaign : null });
  }
  function orderButton(key, text, disabled, fn) {
    var b = btn("btn", text, fn);
    b.nwKey = key;
    if (disabled || reorder.busy) b.setAttribute("disabled", "");
    return b;
  }
  function placeButtons(q, total) {
    function one(text, to) {
      return orderButton("place:" + q.campaign + ":" + text, text, to === q.pos,
                         function () { moveTo(q.campaign, to); });
    }
    return [el("div", "r qmove", [one("First", 1), one("Up", Math.max(1, q.pos - 1)),
                                  one("Down", Math.min(total, q.pos + 1)), one("Last", total)]),
            namesTarget(q) || q.kind === "you" ? el("div", "sm mu", "It keeps waiting for the work above, wherever it stands.") : null];
  }
  function swallowClick() {
    function swallow(e) { e.preventDefault(); e.stopPropagation(); }
    doc.addEventListener("click", swallow, true);
    env.setTimeout(function () { doc.removeEventListener("click", swallow, true); }, 0);
  }
  /* a queue row can be dragged to any place, in the panel and in the whole list */
  function drags(b, q) {
    b.setAttribute("data-cid", q.campaign);
    b.classList.add("qdrag");
    b.addEventListener("pointerdown", function (e) {
      if (e.button || phone() || reorder.busy) return;
      var x = e.clientX, y = e.clientY, ghost = null, over = null;
      function row(ev) {
        for (var n = doc.elementFromPoint(ev.clientX, ev.clientY); n; n = n.parentNode) {
          if (n.getAttribute && n.getAttribute("data-cid")) return n;
        }
        return null;
      }
      function line(n) {
        if (over) { over.classList.remove("qover"); over.classList.remove("qunder"); }
        over = n && n.getAttribute("data-cid") !== q.campaign ? n : null;
        if (over) over.classList.add(posOf(over.getAttribute("data-cid")) > q.pos ? "qunder" : "qover");
      }
      function move(ev) {
        if (!ghost) {
          if (Math.abs(ev.clientX - x) + Math.abs(ev.clientY - y) < 6) return;
          if (!$("h-pv").contains(b)) close(false);
          reorder.dragging = true;
          ghost = el("div", "qghost", q.title);
          $("h-body").appendChild(ghost);
          b.classList.add("qgone");
        }
        stopTimer();
        ev.preventDefault();
        css(ghost, "left", ev.clientX + 12 + "px");
        css(ghost, "top", ev.clientY + 10 + "px");
        line(row(ev));
      }
      function end(ev) {
        doc.removeEventListener("pointermove", move);
        doc.removeEventListener("pointerup", end);
        doc.removeEventListener("pointercancel", end);
        doc.removeEventListener("keydown", esc, true);
        if (!ghost) return;
        var to = over && ev && ev.type === "pointerup" ? posOf(over.getAttribute("data-cid")) : 0;
        line(null);
        ghost.parentNode.removeChild(ghost);
        b.classList.remove("qgone");
        reorder.dragging = false;
        if (ev) swallowClick();
        if (to) moveTo(q.campaign, to);
        else draw();                       /* what arrived during the drag */
      }
      function esc(k) {
        if (k.key !== "Escape") return;
        k.stopPropagation();
        var dragged = !!ghost;
        end(null);
        if (dragged) doc.addEventListener("pointerup", function up() {    /* the release is no click */
          doc.removeEventListener("pointerup", up, true);
          swallowClick();
        }, true);
      }
      doc.addEventListener("pointermove", move);
      doc.addEventListener("pointerup", end);
      doc.addEventListener("pointercancel", end);
      doc.addEventListener("keydown", esc, true);
    });
    return b;
  }

  function workLine(w) {
    return el("div", "r hd", w.identity ? who(w.identity, w.ref, "", true).concat([el("span", "el", w.title)]) :
      [el("b", "", w.ref)]);
  }
  function sugButton(id, form, cls, text) {
    var b = btn(cls, text, function () { answer(id, form); });
    b.nwKey = "sug:" + id + ":" + form;
    if (sug.busy[id]) b.setAttribute("disabled", "");
    return b;
  }
  function sugCard(s) {
    var files = /change the same files: (.*)$/.exec(s.reason || ""), keeps = list(s.keeps);
    var say, why, take;
    if (s.edit === "add_wait") {
      say = "should wait for";
      why = files ? "Both change " + files[1] + ", so side by side they would collide." : s.reason;
      take = "Let it wait";
    } else if (s.edit === "drop_wait") {
      say = "does not need to wait for";
      why = "They share no files, and neither needs the other." +
        (keeps.length ? " It then also waits for " + keeps.join(", ") + ", in its place." : "");
      take = "Stop waiting";
    } else {
      say = "should get priority " + s.priority;
      why = s.reason;
      take = "Set priority " + s.priority;
    }
    return el("div", "sug", [workLine(s.target), el("div", "sm", say), s.other ? workLine(s.other) : null,
      el("div", "sm mu", why),
      num(s.saved_s) > 60 ? el("div", "sm", "It and the work waiting for it finish about " +
                                             N.waitDur(s.saved_s) + " sooner.") : null,
      s.locked ? el("div", "sm mu", "This replaces an order set by hand.") : null,
      sug.err[s.id] ? el("p", "msg err", sug.err[s.id]) : null,
      el("div", "r do", [sugButton(s.id, "apply", "btn pri", take),
                         sugButton(s.id, "dismiss", "btn", "Not this one")])]);
  }

  function changeRow(c) {
    var ref = c.other && c.other.ref, added = list(c.added);
    var say = c.edit === "add_wait" ? "nw: now waits for " + ref :
      c.edit === "drop_wait" ? "nw: no longer waits for " + ref +
        (added.length ? "; now waits for " + added.join(", ") : "") :
      "nw: priority " + c.from + " → " + c.to;
    return el("div", "sug", [workLine(c.target), el("div", "sm", say), el("div", "sm mu", c.reason),
      sug.err[c.id] ? el("p", "msg err", sug.err[c.id]) : null,
      el("div", "r do", [sugButton(c.id, "undo", "btn", "Undo")])]);
  }

  var DRAW = {
    item: function (m) {
      var c = m.card;
      var out = [headRow(c.identity, c.id, c.identity ? (c.size ? "size " + c.size : "") :
                           c.project + (c.size ? ", size " + c.size : ""),
                         c.age === null ? null : aged("", c.age, "", " old")),
                 h3(c.title), steps(c, true)];
      out.push(el("div", "sm mu", [el("b", "", c.sayLong), aged("", c.stateAge, ", ", " in this state")]));
      if (m.hold) {
        out.push(el("div", "wt", ["\u2016 Parks after this step. ",
          el("span", "sm plain", cap(String(m.hold).replace(/^park requested by human: /, "")))]));
      }
      if (c.attempts.length) {
        out.push(h4("Attempts: review score, pass line at " + c.pass),
                 bars(c.attempts, c.pass, { h: 42, w: 20, lab: true, max: 6 }));
      }
      if (m.now) {
        out.push(h4(view.trouble.dead ? "Was running when the runner stopped" : "Now"),
                 el("div", "r", [el("b", "el", m.now.who), el("span", "g", nowGauge(m.now, "t wide")),
                                 nowText(m.now, "sm nw1")]));
        if (m.model) out.push(el("div", "sm mu", m.model));
      } else {
        out.push(h4(c.kind === "waiting" ? "Waiting for" : "Parked"), el("div", "", m.wait),
                 c.parkDetail ? el("div", "sm pre", c.parkDetail) : null);
      }
      out = out.concat(landNodes(c.forecast, c.project), timeNodes(c.time));
      out.push(h4("Cost"), costRow(c), h4("Last moves"));
      m.moves.forEach(function (x) {
        out.push(el("div", "r sm", [aged("mu ago", x.age, "", " ago"),
                                    el("span", "", [x.from + " \u2192 ", el("b", "", x.to)])]));
      });
      return out.concat(behindNodes(m.behind), foot(campaignLink(c.campaign)));
    },
    esc: function (m) {
      var e = m.need.e, c = m.card;
      var named = e.identity || (m.row || {}).identity || null;
      var out = [headRow(named, e.campaign ? shortId(m.row || e) : e.id, e.id,
                         m.age === null ? null : aged("", m.age, m.row && !e.pending ? "parked " : "asked ", " ago")),
                 h3(e.question || e.question_text || "")];
      if (e.pending) out.push(el("div", "wt", "Waiting for the campaign to park"));
      if (c && c.attempts.length) out.push(bars(c.attempts, c.pass, { h: 34, w: 16 }));
      if (c) out.push(h4("Cost"), costRow(c));
      out = out.concat(behindNodes(m.behind));
      out.push(h4("Your answer"), h.forms(e, false), foot(campaignLink(e.campaign)));
      return out;
    },
    park: function (m) {
      var p = m.need.p, park = p.park || {};
      var out = [headRow(p.identity || null, shortId(p), "parked", m.age === null ? null : aged("", m.age, "", " ago")),
                 h3(titleOf(p)), el("div", "", cap(String(park.reason || "parked").replace(/_/g, " "))),
                 p.waits_for_text ? el("div", "mu", "Waits for " + p.waits_for_text) : null,
                 park.detail ? el("div", "sm pre", park.detail) : null,
                 p.fix ? el("code", "", p.fix) : null];
      return out.concat(behindNodes(m.behind), foot(campaignLink(p.campaign)));
    },
    q: function (m) {
      var q = m.q, on = m.on, waits;
      if (q.kind === "run" && on) {
        waits = [el("div", "r hd", who(on.identity, on.id, undefined, true).concat([el("span", "el", on.title)])),
                 el("div", "r", [steps(on), el("b", "", on.say), on.backs ? el("span", "rp", "\u21a9 " + on.backs) : null])];
      } else if (q.kind === "you") {
        waits = [el("div", "r hd", (q.target ? who(q.target.identity, q.target.fallback, undefined, true) : [el("b", "nw1", q.onId)])
          .concat([el("span", "wt", "waits for you")]))];
      } else if (q.kind === "queue" && m.ahead) {
        waits = [el("div", "r hd", who(m.ahead.identity, m.ahead.id, undefined, true).concat([el("span", "el", m.ahead.title)])),
                 el("div", "sm mu wl", ["Number " + m.ahead.pos + " in the queue, "].concat(
                   namesTarget(m.ahead) ? waitNodes(m.ahead, true, true) : ["waits for " + m.ahead.say]))];
      } else {
        waits = [el("div", "", q.kind === "next" ? (view.trouble.dead ? "The runner is stopped." :
                 view.trouble.notStarted ? "The runner has not started yet." :
                 "A slot is free. It starts on the next pass.") : q.kind === "slot" ?
                 "All slots are busy. It is ready to start." : q.target ? waitNodes(q, true, true) : q.say)];
        if (q.target) waits[0].classList.add("wl");
      }
      var place_ = el("span", "pips");
      for (var i = 1; i <= m.total; i++) place_.appendChild(el("i", i === q.pos ? "me" : ""));
      return [headRow(q.identity, q.id, q.identity ? "" : q.project || "", q.ageS === null ? null : aged("", q.ageS, "queued ")), h3(q.title),
              h4("Waits for")].concat(waits, landNodes(q.forecast, q.project), timeNodes(q.time),
              h4("Place in the queue"),
              el("div", "r", [place_, el("span", "sm", q.pos + " of " + m.total)]), placeButtons(q, m.total),
              foot(btn("btn", "Open on the roadmap", goto("#/roadmap"))));
    },
    done: function (m) {
      var d = m.d, loops = d.flow && !d.flow.error ? d.flow.loops : null;
      var good = d.state === "MERGED" || d.state === "HANDED_OFF";
      var word = d.state === "MERGED" ? "\u2713 Merged " + String(d.merged_sha || "").slice(0, 8) :
        d.state === "HANDED_OFF" ? "\u2713 Handed off" : "\u2717 Abandoned";
      return [headRow(d.identity || null, shortId(d), d.identity ? "" : d.project || "", aged("", num(d.finished_age_s), "", " ago")), h3(titleOf(d)),
        kv([[el("span", "mu", "Outcome"), el("b", good ? "gd" : "bd", word), el("span")],
            [el("span", "mu", "Took"), gauge((num(d.duration_s) || 0) / 7200 * 100, "t wide"), el("span", "", dur(d.duration_s))],
            [el("span", "mu", "Cost"), gauge((num(d.cost_usd) || 0) / 15 * 100, "wide"), el("span", "", usd(d.cost_usd))]]),
        h4("Send-backs"), el("b", loops ? "rp" : "", loops === null ? "unavailable" : loops ? "\u21a9 " + loops : "None"),
        foot(campaignLink(d.campaign))];
    },
    usage: function () {       /* SPEC-0893 */
      var out = [h3("Usage limits")];
      list(view.snap.usage).forEach(function (e) {
        out.push(el("div", "", e.text), e.pace ? el("div", "sm mu", e.pace) : null,
                 e.advice ? el("div", "sm wt", e.advice) : null);
      });
      return out.concat(foot());
    },
    waits: function () {       /* SPEC-0794: today's time by project */
      var w = view.snap.waits_today, out = [h3("Where the time went today")];
      if (isErr(w)) return out.concat(el("div", "mu", "unavailable"), foot());
      var period = dayPeriod(w);
      if (list(w.projects).length) out.push(el("div", "sm mu", "Items at any time today, on average"));
      list(w.projects).forEach(function (p) {
        out.push(el("div", "r hd proj", tag(p.project)),
                 timeBars(p.work_s, p.held_s, p.causes, p.limits, w.limit_labels, period));
        if (p.turn_s >= 60) {
          out.push(el("div", "sm mu", N.itemsWords(p.turn_s, period) +
                      " waiting their turn behind other work, not counted"));
        }
      });
      if (!list(w.projects).length) out.push(el("div", "mu", "Nothing yet today."));
      return out.concat(el("div", "sm mu note", "Parked time is not counted either."), foot());
    },
    cost: function () {
      var rows = view.cards.map(function (c) { return [c.id, c.cost, c.identity]; })
        .concat(view.delivered.filter(function (d) { return d.cost_usd > 0; })
                .map(function (d) { return [shortId(d), d.cost_usd, d.identity]; }))
        .sort(function (a, b) { return b[1] - a[1]; });
      var top = rows.length ? rows[0][1] || 1 : 1;
      return [h3(usd(view.totals.spend_today_usd) + " today"), kv(rows.map(function (r) {
        return [el("span", "sm hd", who(r[2], r[0], "", true)), gauge(r[1] / top * 100, "wide"), el("b", "sm", usd(r[1]))];
      })), foot()];
    },
    slots: function () {
      var s = view.snap.slots || {};
      return [h3(s.text || (s.busy || 0) + " of " + (s.total || 0) + " campaign slots busy"),
        kv(view.cards.filter(function (c) { return c.kind === "active"; }).slice(0, 12).map(function (c) {
          return [steps(c), c.identity ? el("span", "sm hd", who(c.identity, c.id, "", true)) : el("span", "el sm", c.id),
                  el("span", "sm", c.say)];
        }))].concat(tuningLines(), foot(btn("btn", "Flow across campaigns", goto("#/flow"))));
    },
    gates: function () {
      var pools = pooled(), s = view.snap;
      var main = mainName(s);
      var rows = [[el("span", "wname", main || ""), pips(pools.local.held, pools.local.slots),
                   el("b", "", pools.local.held + " of " + pools.local.slots)]];
      pools.workers.forEach(function (w) {
        var marks = [!w.enabled && "disabled", w.cooldown && "cooldown",
                     w.draining && "finishing, takes no new work",
                     w.updating && "updating"].filter(Boolean).join(", ");
        rows.push([el("span", "wname", w.name + (marks ? " (" + marks + ")" : "")), pips(w.held, w.slots),
                   el("b", "", w.held + " of " + w.slots)]);
      });
      var out = [h3("Where checks run"), isErr(s.gate_pools) || isErr(s.gate_slots) ?
                 el("div", "mu", "unavailable") : kv(rows), h4("Running")];
      var running = list(s.active).filter(function (r) { return r.gate_hold; });
      running.forEach(function (r) {
        var prog = r.gate_hold.progress, pct = prog ? num(prog.percent) : null;
        out.push(el("div", "r hd", who(r.identity, shortId(r), "sm nw1", true).concat([
          el("span", "g", pct === null ? null : gauge(pct, "t wide")),
          el("span", "sm wname", pct === null ? placeName(r.gate_hold.pool, main) || "" : Math.round(pct) + "%")])));
      });
      var jobs = s.gate_pools && !isErr(s.gate_pools) ? list(s.gate_pools.gate_jobs) : [];
      jobs.forEach(function (j) {
        var tagged = !!view.snap.project_slots;
        out.push(el("div", "r sm hd", [tagged ? tag(j.project) : null, el("b", "nw1", "gate job " + j.job),
          el("span", "el", [tagged ? null : j.project, j.branch].filter(Boolean).join(" ")), el("span", "mu", j.where)]));
      });
      if (!running.length && !jobs.length) out.push(el("div", "mu", "Nothing is running."));
      return out.concat(foot());
    },
    runner: function () {
      var i = runnerInfo(), t = view.trouble;
      /* SPEC-0875: in every form, what stopped and what to do, then why a phone needs Tailscale */
      function say(text) { return el("div", "note", text); }
      var cond = i.health.conductor, sts = i.health.stewards, draining = i.runner.draining;
      var dev = develops(view.snap), updating = nwUpdating(view.snap);
      var update = dev && i.runner.update;                /* SPEC-0971: the server's sentence */
      /* SPEC-0874: one that a usage limit covers is not told to start: it waits for TIME */
      function outOfUsage(who, until) {
        var gen = Date.parse(view.snap.generated_at) || Date.now();
        return say(who + " is out of usage until " + untilClock(Date.parse(until), gen) + ".");
      }
      var conductor = "The conductor, the agent session that handles parked items,";
      var absence = (cond && !isErr(cond) && cond.absence) || {};
      var notes = [absence.state === "out_of_usage" ? outOfUsage(conductor, absence.until) :
        (t.conductorDown || absence.state === "not_following") &&
          say(conductor + " stopped. Start it in a terminal: nw queue conductor-launch")]
        .concat(stoppedStewards(i.health).map(function (s) {
          var project = String(s.address).slice("steward:".length);
          var helper = "The helper for " + project + " (its steward)";
          return s.until ? outOfUsage(helper, s.until) :
            say(helper + " stopped. Start it: nw queue steward-launch " + project);
        }), update && say(update.line),
          draining && !updating && !(update && draining.reason === "code_changed") &&
          say(draining.reason === "code_changed" ?
          "The runner is restarting on new nw code and takes no new work until then. Nothing to do." :
          "It finishes the running work and stops. Start it again after that."))
        .concat(tempLines(view.snap).map(say));
      function card(nodes) { return nodes.concat(notes, foot(), say(PHONE)).filter(Boolean); }
      if (t.dead || t.notStarted) {
        /* SPEC-0869: the server names the command that works on this install */
        var text = i.runner.command || null, command = null, copy = null;
        if (text) {
          command = el("code", "", text);
          copy = btn("btn", "Copy the command", function () {
            function copied() { copy.textContent = "Copied"; }
            function select() { if (env.select) env.select(command); }
            var done = env.copy && env.copy(text);
            if (done && done.then) done.then(copied, select);
            else if (done) copied();
            else select();
          });
        }
        var said = t.notStarted ?
          [h3("Not started yet"), el("div", "", "The queue starts nothing until the runner runs.")] :
          [h3(i.beat === null ? "The runner is stopped" : "", "bd"),
           i.beat === null ? null : add(h3(null, "bd"), aged("", i.beat, t.staleLease ?
             "The runner has not answered for " : "The runner stopped ", t.staleLease ? "" : " ago", spelled)),
           el("div", "", "Running steps are frozen where they were. The queue starts nothing.")];
        said = said.filter(function (n) { return n && n.textContent; });
        return said.concat(notes, configRows(), command ? [h4(t.notStarted ? "Start it" : "Start it again"), command, foot(copy)] :
          [foot()], say(PHONE)).filter(Boolean);
      }
      var code = i.runner.runner_code, hw = i.health.herdr_watch;
      /* a live runner's beat moves no `rev`, so this is measured in the data, not to now: an
         age would grow for ever on a quiet queue */
      var rows = [["Last heartbeat", i.beat === null ? "unknown" : dur(i.beat) + " before the last change"],
        ["Conductor", isErr(cond) ? "unavailable" : cond && cond.pid ? "on" :
          cond && num(cond.cursor_age_s) !== null ? "off" : "none"],
        ["Project steward", isErr(sts) ? "unavailable" : list(sts).filter(function (s) { return s.pid; }).length + " on"],
        dev ? ["Code", code && code.stale ? "stale" : "up to date"] : null,
        updating ? null : ["Takes new work", draining ? "no" : "yes"],          /* SPEC-0861 */
        dev ? ["herdr watch", isErr(hw) ? "unavailable" : !hw ? "n/a" : hw.running ? "running" : "not running"] : null]
        .filter(Boolean);
      return card([h3(isErr(i.runner) ? "Runner: unavailable" : "Runner is alive"), kv(rows.map(function (r) {
        return [el("span", "mu", r[0]), el("span"), typeof r[1] === "string" ? el("b", "", r[1]) : r[1]];
      }))].concat(configRows(), [updating ? el("div", "", UPDATING) : null]));
    },
    /* SPEC-0846: one row per project, in the order of the snapshot (worst first) */
    main: function () {
      if (isErr(view.snap.main)) return [h3("Main: unavailable"), foot()];
      var rows = mainRows();
      var fixing = rows.filter(function (r) { return r.state === "failing" && r.fix_campaign; })[0];
      return [h3("Main")].concat(rows.length ? rows.map(mainRow) : el("div", "mu", "No projects are registered."),
        foot(fixing ? campaignLink(fixing.fix_campaign, "Open the failing check") : null));
    },
    reviews: function () {
      return [h3("Spec reviews")].concat(reviewRows().map(function (r) {
        return el("div", "r sm hd", who(r.identity, r.spec_id || "-", undefined, true).concat([el("span", "grow", r.status),
          r.status === "running" ? aged("mu", since(r.started_at, view.genMs)) : el("span", "mu", dur(r.duration_s))]));
      }), foot());
    },
    auto: function () {
      var rows = autoRows();
      /* a reversed entry leaves the list at once: its result stays here */
      var said = h.flash().filter(function (f) { return f.auto; })
        .map(function (f) { return el("p", "msg " + f.cls, f.text); });
      if (!rows.length && !said.length) return null;
      return [h3("Auto-answered")].concat(said, rows.map(function (e) { return h.forms(e, true); }), foot());
    },
    apply: function () {       /* SPEC-0766: answered, not yet applied; read-only */
      var rows = applyRows();
      if (!rows.length) return null;
      return [h3("To apply")].concat(rows.map(function (e) {
        return el("div", "", [
          el("div", "r sm hd", [el("b", "nw1", e.id), el("span", "el grow", e.subject || ""),
            el("span", "mu nw1", "carried out by " + e.carrier)]),
          el("p", "sm", e.question || ""),
          el("p", "sm mu", ["answered by " + e.answered_by + " ",
            aged("", since(e.answered_at, view.genMs), "", " ago"), ": " + (e.answer || "")])]);
      }), foot());
    },
    work: function (m) {
      var e = m.entry, built = list(e.built_by), adding = work.adding[e.key];
      var words = function (v) { return String(v || "").replace(/_/g, " "); };
      return [h3(e.title), el("div", "sm mu", words(e.verdict)), el("div", "sm", e.evidence),
        built.length ? el("div", "sm mu", "Built by " + built.join(", ")) : null,
        e.note ? el("div", "sm mu", e.note) : null,
        list(e.members).length ? el("div", "sugs wrows", list(e.members).map(function (x) {
          return el("div", "sm", x.id + " " + words(x.verdict) + ": " + x.evidence);
        })) : null,
        work.err[e.key] ? el("p", "msg err", work.err[e.key]) : null,
        workConfirmBox(e.key), adding ? adding.node : null, foot()];
    },
    order: function () {
      var open_ = suggestions(), made = changes();
      if (!open_.length && !made.length) return [h3("Order suggestions"), el("div", "mu", "None left."), foot()];
      return [h3(orderWords()), el("div", "sugs", open_.map(sugCard).concat(made.map(changeRow))), foot()];
    },
    mine: function () {
      var snap = view.snap;
      var lines = moves().map(function (m) {
        var q = view.queue.filter(function (x) { return x.campaign === m.campaign; })[0];
        var raw = q ? null : list(snap.needs_you).concat(list(snap.conductor_handling), list(snap.waiting))
          .filter(function (x) { return x.campaign === m.campaign; })[0];
        var identity = q ? q.identity : raw && raw.identity;
        return el("div", "r hd", (identity ? who(identity, q ? q.id : shortId(raw), "sm") : []).concat(
          [el("span", "el grow", q ? q.title : m.title || m.campaign),
           el("span", "sm mu nw1", "from " + m.from + (q ? " to " + q.pos : ", parked"))]));
      });
      return [h3("You changed the order"), el("div", "ls", lines),
              el("div", "sm mu", "nw does not change an order you set."),
              el("div", "r qmove", [
                orderButton("undo", "Undo the last move", false, function () { sendOrder({ form: "undo" }); }),
                orderButton("undo_all", "Undo all", false, function () { sendOrder({ form: "undo_all" }); })]),
              foot()];
    },
    list: function (m) {
      var title, rows;
      if (m.arg === "work") {
        var entries = workEntries(), notes = workNotes();
        return [h3(view.queue.length ? "Work suggestions" : "Suggested next"),
          el("div", "sugs wrows", entries.map(workRow))].concat(notes,
          entries.length || notes.length ? [] : el("div", "mu", "None left."), foot());
      }
      if (m.arg === "q") {
        title = "The whole queue";
        rows = view.queue.map(function (q) {
          var wait = q.target && q.kind !== "you" ? waitNodes(q, true) : [q.say];
          return drags(trig("hd", q.key, [el("span", "n", q.pos)].concat(q.identity ? who(q.identity, q.id, "sm") : [],
            [el("span", "el grow", q.title), el("span", "sm wl " + (q.kind === "you" ? "wt" : "mu"), wait)])), q);
        });
      } else if (m.arg === "d") {
        title = view.delivered.length + " delivered in the last 24 hours";
        rows = view.delivered.map(function (d) {
          return trig("hd", "done:" + d.campaign, [outcome(d)].concat(d.identity ? who(d.identity, shortId(d), "sm") : [],
            [el("span", "el grow", titleOf(d))]));
        });
      } else if (m.arg === "needs") {
        title = view.needs.length + " need you";
        rows = view.needs.map(function (n) {
          var x = n.e || n.p;
          return trig("hd", n.key, who(x.identity, n.e ? n.e.id : shortId(n.p), "sm nw1").concat(
            [el("span", "el grow", x.question || (x.park || {}).reason || "")]));
        });
      } else {
        var folded = view.cards.filter(function (c) { return (view.folded || []).indexOf(c.campaign) >= 0; });
        title = folded.length + " more running";
        rows = folded.map(function (c) { return trig("hd", c.key, itemRow(c)); });
      }
      var ls = el("div", "ls", rows), more = el("div", "ls-more none");
      ls.addEventListener("scroll", function () { sayBelow(ls, more); });
      return [h3(title), ls, more, foot()];
    }
  };

  /* ---- the page ---- */

  function reviewRows() {
    return list(view.snap.spec_reviews).filter(function (r) { return r.status === "running" || r.status === "failed"; });
  }
  function autoRows() {
    var inbox = view.snap.inbox || {};
    return list(inbox.auto_applied).filter(function (e) { return !last.gone[e.id]; });
  }
  function applyRows() {
    var inbox = view.snap.inbox || {};
    return list(inbox.awaiting_apply);
  }
  /* SPEC-0974: the setting advice, inside the slots' own area: one line each, with its actions */
  function tuningLines() {
    var t = view.snap.tuning;
    if (!t || isErr(t)) return [];
    if (t.note) return [el("div", "mu note", t.note)];
    var words = { apply: "Apply", dismiss: "Dismiss", undo: "Undo" };
    return list(t.lines).map(function (line) {
      var said = el("div", "mu note");
      var row = [el("span", "", line.text), line.evidence ? el("div", "sm mu", line.evidence) : null];
      list(line.actions).forEach(function (form) {
        row.push(btn("btn", words[form], function () {
          h.tune(line.id, form).then(function (res) {
            if (res.ok) h.refetch(); else said.textContent = res.error;
          });
        }));
      });
      return el("div", "r sm tuning", row.concat(said));
    });
  }
  function pooled() {
    var s = view.snap, pools = s.gate_pools && !isErr(s.gate_pools) ? s.gate_pools : null;
    var slots = s.gate_slots && !isErr(s.gate_slots) ? s.gate_slots : null;
    var local = pools && pools.local ? pools.local :
      { slots: slots ? slots.total : 0, held: slots ? list(slots.held).length : 0 };
    var workers = pools ? list(pools.workers) : [];
    return { local: local, workers: workers };
  }
  function pips(busy, total) {
    var out = el("span", "pips");
    for (var i = 0; i < total; i++) out.appendChild(el("i", i < busy ? "y" : ""));
    return out;
  }

  function strip() {
    var t = view.trouble, snap = view.snap, facts = [el("h1", "", [view.running + " ", el("span", "", view.rest.trim())])];
    function fact(key, bad, kids) { facts.push(trig("fact" + (bad ? " " + bad : ""), key, kids)); }
    facts.push(mainFact());
    if (isErr((snap.health || {}).runner)) fact("runner:", "", "runner unavailable");
    else if (t.dead) fact("runner:", "bad", el("b", "", "\u25a0 " + (t.staleLease ? WORDS.stale : "runner stopped")));
    else if (t.notStarted) fact("runner:", "", el("b", "", "runner not started yet"));
    else fact("runner:", "", [el("span", "gd", "\u2713"), " runner"]);
    if (t.conductorText) fact("runner:", "bad", el("b", "", "\u25a0 " + t.conductorText));
    if (t.stewardText) fact("runner:", "warn", el("b", "", "! " + t.stewardText));
    var s = snap.slots || {};
    if (isErr(s)) fact("slots:", "", "slots unavailable");
    else fact("slots:", "", [s.text ? "" : "slots ", pips(s.busy || 0, s.total || 0), " ",
      el("b", s.text ? "counts" : "", s.text || (s.busy || 0) + "/" + (s.total || 0))]);
    if (isErr(snap.gate_pools) || isErr(snap.gate_slots)) fact("gates:", "", "checks unavailable");
    else {
      var pools = pooled();
      var on = pools.workers.filter(function (w) { return w.enabled; });
      var main = mainName(snap);
      var count = function (m) { return el("b", "", m.held + "/" + m.slots); };
      if (!main) fact("gates:", "", ["checks ", count(pools.local)]);
      else {
        /* SPEC-0862: every machine by its own name; a name and its count wrap together */
        var shown = [[main, pools.local]].concat(on.map(function (w) { return [w.name, w]; }));
        var machines = ["checks: "];
        shown.forEach(function (m, i) {
          machines.push(i ? " " : null, el("span", "mach", [el("span", "mname", m[0]), " ", count(m[1]),
                                                            i < shown.length - 1 ? "," : null]));
        });
        fact("gates:", "", el("span", "machines", machines));
      }
    }
    if (isErr(snap.usage)) fact("usage:", "", "usage unavailable");
    else if (list(snap.usage).length) fact("usage:", "", usageWords(list(snap.usage)));
    var w = snap.waits_today;              /* an older server's document has none */
    if (isErr(w)) fact("waits:", "", "held up unavailable");
    else if (w) fact("waits:", "", ["held up ", el("b", "", heldShare(w.projects) + "%")]);
    if (isErr(snap.totals)) fact("cost:", "", "today unavailable");
    else fact("cost:", "", ["today ", el("b", "", usd(view.totals.spend_today_usd))]);
    if (isErr(snap.spec_reviews)) fact("reviews:", "", "spec reviews unavailable");
    else if (reviewRows().length) fact("reviews:", "", ["spec reviews ", el("b", "", reviewRows().length)]);
    if (autoRows().length) fact("auto:", "", [el("b", "", autoRows().length), " auto-answered"]);
    if (applyRows().length) fact("apply:", "", [el("b", "", applyRows().length), " to apply"]);
    return facts;
  }

  function alarm() {
    var t = view ? view.trouble : null;
    if (last.lost) {
      var bar = el("div", "alarm lost");
      bar.setAttribute("role", "alert");
      if (last.updating) {
        var when = "Data from " + last.updating + ", updating.";
        return add(bar, last.held ? [el("b", "", when)]     /* SPEC-0716: no restart */
          : [el("b", "", "The dashboard restarted."), el("span", "", when)]);
      }
      if (last.lost === "denied") add(bar, el("b", "", "This device may not see the dashboard."));
      else {
        var from = last.sinceMs;
        add(bar, [live(el("b"), function (n) {
          n.textContent = "\u2016 No new data for " + dur((env.now() - from) / 1000) + ".";
        }), el("span", "", "What you see is old" + (last.asOf ? ": data as of " + last.asOf : "") + ".")]);
      }
      add(bar, btn("", "Retry", function () { h.retry(); }));
      return bar;
    }
    if (!t || !t.dead) return null;
    var frozen = view.cards.filter(function (c) { return c.frozen; }).length;
    var beat = runnerInfo().beat;
    var head = beat === null ? el("b", "", "\u25a0 The runner is stopped") :
      el("b", "", aged("", beat, "\u25a0 The runner " + (t.staleLease ? "has not answered for " : "stopped "), t.staleLease ? "" : " ago"));
    var red = el("div", "alarm", [head, el("span", "", "Nothing moves until it starts again. " + frozen +
      " running item" + (frozen === 1 ? " is" : "s are") + " frozen."), trig("", "runner:", "How to restart")]);
    red.setAttribute("role", "alert");
    return red;
  }

  function needBar(n) {
    var e = n.e, p = n.p, item = e || p;
    var row = list(view.snap.needs_you).concat(list(view.snap.active))
      .filter(function (r) { return r.campaign === item.campaign; })[0] || item;
    var short = e ? e.question || "" : cap(String((p.park || {}).reason || "parked").replace(/_/g, " ")) +
      ((p.park || {}).detail ? ": " + String(p.park.detail).split("\n")[0] : "");
    var opts = e && !e.error ? list(e.options).slice() : [];
    opts.sort(function (a, b) { return (String(b.n) === String(e.recommendation)) - (String(a.n) === String(e.recommendation)); });
    var keep = width() >= 1800 ? 2 : phone() || !e || e.recommendation === null || e.recommendation === undefined ? 0 : 1;
    var named = item.identity || row.identity, title = item.spec_title || row.spec_title || "";
    return el("div", "need-bar", [
      named ? el("span", "nb sm", [el("b", "nw1", "! Needs you")].concat(
          who(named, item.campaign ? shortId(row) : item.id, undefined, true), [el("span", "el", title)])) :
        el("span", "el sm", [el("b", "", "! Needs you"), " \u00a0" + (item.campaign ? shortId(row) : item.id) + " " + title]),
      el("span", "q1", cap(short)),
      el("span", "bt", opts.slice(0, keep).map(function (o) { return trig("btn", n.key, o.label); })
         .concat(trig("btn pri", n.key, "Answer")))]);
  }

  function needsFailed() {
    var inbox = view.snap.inbox || {};
    return [["Escalations", inbox.escalations], ["Parked campaigns", inbox.parks]]
      .filter(function (x) { return isErr(inbox) || isErr(x[1]); }).map(function (x) { return x[0]; });
  }

  function needs() {
    var all = view.needs, failed = needsFailed();
    if (!all.length && !failed.length) return null;
    var bars_ = all.slice(0, all.length > 2 ? 1 : 2).map(needBar);
    if (all.length > 2) {
      bars_.push(el("div", "need-bar", [el("span", "q1", "+ " + (all.length - 1) + " more need you"),
                                        el("span", "bt", trig("btn pri", "list:needs", "Show them"))]));
    }
    failed.forEach(function (name) {
      bars_.push(el("div", "need-bar", el("span", "q1", "! " + name + " unavailable")));
    });
    var out = el("section", "needs", bars_);
    out.setAttribute("aria-label", "Needs you");
    return out;
  }

  function card(c, d) {
    var parked = c.kind === "conductor";      /* SPEC-0816: amber, with the reason as the run line */
    var cls = "it" + (d === "L" ? " L" : "") + (c.hold || parked ? " pk" : "") + (parked ? " parked" : "") +
      (c.kind !== "active" ? " still" : "");
    var sent = c.backs ? el("span", "rp nw1", "\u21a9 " + c.backs) : null;
    var tag = c.hold ? el("span", "wt nw1", "\u2016 parks " + (d === "L" ? "after this step" : "next")) : null;
    var third = c.why;
    var time = d === "S" ? null : N.landsText(c.forecast);
    if (d === "L") {
      var words = c.sentWords ? el("span", "el sm", [el("span", c.backs ? "rp" : "mu", c.sentWords + (c.backs ? " " : c.rounds ? ", " : "")),
                                                     el("span", "mu", c.rounds)]) : null;
      var ended = c.attempts.filter(function (a) { return a.end; });
      return trig(cls, c.key, [
        el("span", "r hd", who(c.identity, c.id).concat([plainProject(c, "mu sm nw1"), el("span", "el", c.title),
                         aged("sp mu sm nw1", c.stateAge, "", " in this state")])),
        el("span", "r", [el("span", parked ? "st wt" : "st", c.sayLong), words]),
        time ? el("span", "r sm", [el("span", "el mu", c.hold ? tag : third), el("span", "sp mu nw1", "lands " + time)]) :
          el("span", "el sm mu", c.hold ? tag : third),
        el("span", "trk", [c.backs ? bars(ended, c.pass, { h: 26, w: 18, lab: true, max: width() < 1400 && view.cards.length > 1 ? 3 : 4 }) : null,
                           el("span", "box", steps(c, true))]),
        el("span", "r sm", (parked ? [el("span", "el wt", c.parkText)] :
          [el("b", "el", c.now.who), nowGauge(c.now, "t"), nowText(c.now, "mu nw1")]).concat([
          el("span", "sp mu nw1", c.behind.length ? c.behind.length + " queued behind it" : ""),
          el("b", "", usd(c.cost)), costGauge(c), el("span", "mu", capText(c))]))]);
    }
    var line = d === "M" ? [third, c.behind.length ? c.behind.length + " queued behind it" : ""].filter(Boolean).join(", ") : null;
    return trig(cls, c.key, [
      el("span", "r sm hd", who(c.identity, c.id).concat([plainProject(c, "mu el"), aged("sp mu nw1", c.stateAge)])),
      el("span", "el full", c.title),
      el("span", "r", [el("span", parked ? "st el wt" : "st el", c.say), el("span", "sp sm nw1", [sent, " ", c.hold ? tag :
        c.left === null ? null : el("span", "mu", counted(c.left, "fix", "fixes") + " left")])]),
      d !== "M" ? null : time ? el("span", "r sm mu full", [el("span", "el", line), el("span", "sp nw1", "lands " + time)]) :
        el("span", "el sm mu full", line),
      el("span", "r sm", parked ? el("span", "el wt", c.parkText) :
        [el("span", "el", c.now.who), el("span", "sp"), nowGauge(c.now, "t"), nowText(c.now, "mu nw1")]),
      el("span", "r sm", [steps(c), el("span", "sp"), el("b", "", usd(c.cost)), el("span", "mu nw1", capText(c))])]);
  }

  function qRow(q, two) {
    var tone = q.kind === "you" ? "wt" : q.kind === "next" ? "gd" : "mu";
    var named = q.identity ? who(q.identity, q.id, "") : [];
    var time = N.landsText(q.forecast);
    return drags(trig("q", q.key, [el("span", "n", q.pos), two ?
      el("span", "tx", [el("span", "el", q.title), q.identity ?
        el("span", "sm meta", named.concat(el("span", "wl " + tone, waitNodes(q, true)),
          time ? el("span", "mu nw1 land", "lands " + time) : null)) :
        el("span", "el sm " + tone, waitNodes(q, true))]) : null].concat(two ? [] :
      named.concat(el("span", "el t", q.title), el("span", "sm w " + (q.identity ? "wl " : "el ") + tone,
                                                  waitNodes(q, false)),
                   time ? el("span", "sm mu nw1", "lands " + time) : null))), q);
  }
  function dRow(d, two) {
    var age = num(d.finished_age_s), cost = d.cost_usd ? ", " + usd(d.cost_usd) : "";
    var named = d.identity ? who(d.identity, shortId(d), "") : [];
    return trig("q", "done:" + d.campaign, [el("span", "n", outcome(d)), two ?
      el("span", "tx", [el("span", "el", titleOf(d)), d.identity ?
        el("span", "sm meta", named.concat(aged("mu", age, "", cost))) :
        aged("el sm mu", age, "", " ago" + cost)]) : null].concat(two ? [] :
      named.concat(el("span", "el t", titleOf(d)), aged("sm w mu", age))));
  }

  function dock(H) {
    var snap = view.snap, ph = phone();
    var L = dockLayout(H, width(), view.queue.length, view.delivered.length, ph);
    function panel(title, count, more, key, label, body) {
      var head = el("h2", "", [title, el("em", "", count)]
        .concat(key === "list:q" ? mineHead().concat(orderHead(), workHead(), idleHead()) : []));
      if (more) head.appendChild(trig("", key, more + " more"));
      var s = el("section", "panel", [head, body]);
      s.setAttribute("aria-label", label);
      return s;
    }
    function muted(text) { return el("span", "mu pad", text); }
    var queue, done, suggested = null, first = null;
    if (isErr(snap.backlog)) queue = muted("unavailable");
    else if (!view.queue.length) {                 /* SPEC-0870 */
      var entries = workEntries().slice(0, 5), notes = workNotes(), top;
      if (entries.length) {
        suggested = el("div", "wrows", entries.map(workRow));
        top = [el("div", "wlabel", "Suggested next"), suggested];
      } else {
        /* SPEC-0869: a new user's empty queue names the next command */
        first = N.firstStep(doc, snap.first_step);
        top = [first ? el("div", "pad", [el("span", "mu", "Nothing is queued."), first]) : muted("Nothing is queued.")]
          .concat(isErr(snap.work) ? muted("work suggestions unavailable") : []);
      }
      queue = top.length === 1 && !notes.length ? top[0] : el("div", "wdock", top.concat(notes));
    } else {
      queue = el("div", "cols", view.queue.slice(0, L.queueShown).map(function (q) { return qRow(q, L.two); }));
      css(queue, "grid-template-rows", rowTracks(queue, L.rows, L.rowH, L.two));
      css(queue, "grid-auto-columns", "minmax(0,1fr)");
    }
    if (isErr(snap.delivered)) done = muted("unavailable");
    else {
      done = el("div", "cols down", view.delivered.slice(0, L.doneShown).map(function (d) { return dRow(d, L.two); }));
      css(done, "grid-auto-rows", view.snap.project_slots ? "minmax(" + L.rowH + "px,max-content)" : L.rowH + "px");
    }
    view.dock = { L: L, queue: queue, done: done, suggested: suggested };
    view.dock.panels = [panel("Queued", view.queue.length, L.queueMore, "list:q", "Queued", queue),
                        panel("Delivered today", view.delivered.length, L.doneMore, "list:d", "Delivered today", done)];
    return el("div", first ? "dock first" : "dock", view.dock.panels);
  }

  function rowTracks(box, rows, height, two) {
    /* SPEC-0777: a time can wrap a two-line row. Rows with times take their content's height (at
       least `height`), so none overlaps the next and fitDock counts those that no longer fit */
    if (two && !phone() && view.queue.some(function (q) { return N.landsText(q.forecast); })) {
      box.classList.add("timed");
      css(box, "--row-h", height + "px");
      return "repeat(" + rows + ",min-content)";
    }
    var size = view.snap.project_slots ? "minmax(" + height + "px,max-content)" : height + "px";
    return "repeat(" + rows + "," + size + ")";
  }

  /* ---- SPEC-0692: fit what was drawn, from real heights ---- */

  function sayMore(panel, key, hidden) {
    var head = panel.children[0];
    var old = head.children[head.children.length - 1];
    if (old && (old.tagName || old.tag || "").toLowerCase() === "button") {
      if (old.textContent === hidden + " more") return;
      unregister(old);
      head.removeChild(old);
    }
    if (hidden) head.appendChild(trig("", key, hidden + " more"));
  }
  function dropLast(box) {
    var last_ = box.children[box.children.length - 1];
    unregister(last_);
    box.removeChild(last_);
  }
  /* the old rows leave the maps before the new ones are made, so the new ones are the anchors */
  function redraw(box, items, row) {
    Array.prototype.forEach.call(box.children, unregister);
    box.replaceChildren.apply(box, items.map(row));
  }
  function tooTall(box) { return box.scrollHeight > box.clientHeight + 1; }
  function tooWide(box) {
    return Array.prototype.some.call(box.children, function (row) { return row.scrollWidth > row.clientWidth + 1; });
  }

  /* one-line rows that do not fit their line become two-line rows; rows that do not fit the panel
     leave it and are counted in `more`. Nothing is measured where nothing has a size. */
  function fitDock() {
    var d = view.dock;
    if (!d || phone()) return;
    var queue = d.queue, done = d.done, two = d.L.two;
    if (!two && ((queue.clientWidth && tooWide(queue)) || (done.clientWidth && tooWide(done)))) {
      two = true;
      var rowH = Math.max(40, d.L.rowH);
      if (!isErr(view.snap.backlog) && view.queue.length) {
        redraw(queue, view.queue.slice(0, d.L.queueShown), function (q) { return qRow(q, true); });
        css(queue, "grid-template-rows", rowTracks(queue, d.L.rows, rowH, true));
      }
      if (!isErr(view.snap.delivered)) {
        redraw(done, view.delivered.slice(0, d.L.doneShown), function (x) { return dRow(x, true); });
        css(done, "grid-auto-rows", "minmax(" + rowH + "px,max-content)");
      }
    }
    var rows = d.L.rows, shown = d.L.queueShown;
    if (!isErr(view.snap.backlog) && view.queue.length && queue.clientHeight) {
      while (rows > 1 && tooTall(queue)) {
        rows -= 1;
        shown = Math.min(shown, rows * d.L.cols);
        while (queue.children.length > shown) dropLast(queue);
        css(queue, "grid-template-rows", rowTracks(queue, rows, two ? Math.max(40, d.L.rowH) : d.L.rowH, two));
      }
      sayMore(d.panels[0], "list:q", view.queue.length - shown);
    }
    var box = d.suggested;                                      /* SPEC-0870 */
    if (box && box.clientHeight) {
      while (box.children.length > 1 && tooTall(box)) dropLast(box);
      sayMore(d.panels[0], "list:work", workEntries().slice(0, 5).length - box.children.length);
    }
    if (!isErr(view.snap.delivered) && done.clientHeight) {
      while (done.children.length > 1 && tooTall(done)) dropLast(done);
      sayMore(d.panels[1], "list:d", view.delivered.length - done.children.length);
    }
  }

  /* the pixels the tallest card head takes beyond its one line */
  function headExtra() {
    var most = 0;
    (function look(node) {
      if (node.classList && node.classList.contains("hd") && node.parentNode && node.parentNode.classList.contains("it")) {
        most = Math.max(most, (node.offsetHeight || 0) - 18);
      }
      Array.prototype.forEach.call(node.children || [], look);
    })($("h-body"));
    return most > 3 ? most : 0;
  }

  function body(alarmShown, head) {
    var ph = phone(), cards = view.cards, n = cards.length, out = [needs()];
    var lost = [["active", "Running items"], ["waiting", "Waiting items"], ["conductor_handling", "Items the conductor has"]]
      .filter(function (s) { return isErr(view.snap[s[0]]); })
      .map(function (s) { return s[1] + " are unavailable"; });
    /* a note takes no more than the alarm bar does */
    var layout = gridLayout(n, width(), phone() ? height() : below(), view.needs.length > 0 || needsFailed().length > 0,
                            alarmShown || (n > 0 && lost.length > 0), head);
    view.folded = [];
    var grid;
    if (lost.length && !n) grid = el("div", "panel none", lost.join(". "));
    else if (!n) {
      var unstarted = view.trouble.notStarted, command = unstarted && runnerInfo().runner.command;
      grid = el("div", unstarted ? "panel none unstarted" : "panel none", [el("b", "", "Nothing is running"),
        el("span", "mu", view.trouble.dead ? "The runner is stopped." : unstarted ? "The runner has not started yet." :
           view.queue.length ? "The next item starts within 20 seconds." : "The queue is empty."),
        command ? el("code", "", command) : null]);
      css(grid, unstarted ? "min-height" : "height", "76px");
    } else if (ph) {
      grid = el("div", "grid", cards.map(function (c) { return el("div", "cell", card(c, "M")); }));
    } else if (n === 1) {
      grid = el("div", "grid", card(cards[0], "L"));
      css(grid, "grid-auto-rows", layout.cardHeight + "px");
    } else {
      var split = layout.folded ? foldCalm(cards, layout.folded) : [cards, []];
      view.folded = split[1].map(function (c) { return c.campaign; });
      grid = el("div", "grid", split[0].map(function (c) { return card(c, layout.density); }));
      if (split[1].length) {
        grid.appendChild(trig("more", "list:cards", [el("b", "", "+ " + split[1].length + " more running"),
                                                     el("span", "sm", "those sent back least")]));
      }
      css(grid, "grid-template-columns", "repeat(" + layout.cols + ",minmax(0,1fr))");
      css(grid, "grid-auto-rows", layout.cardHeight + "px");
    }
    if (lost.length && n) out.push(el("div", "mu", lost.join(". ")));
    out.push(grid, dock(ph ? 999 : layout.dockHeight));
    return out.filter(Boolean);
  }

  function put(id, nodes) { var host = $(id); host.replaceChildren.apply(host, nodes.filter(Boolean)); }

  function paint(head) {
    triggers = {};
    twins = {};
    ticks = pageTicks = [];
    var bar = alarm();
    if (view) {
      put("h-strip", strip());
      put("h-alarm", [bar]);
      put("h-body", body(!!bar, head));
    } else {
      put("h-strip", [el("h1", "", last.lost ? "" : "Loading")]);
      put("h-alarm", [bar]);
      put("h-body", []);
    }
  }

  function draw() {
    var page = $("h-body");
    if (!page || reorder.dragging) return;      /* SPEC-0802: no redraw under a drag */
    var focused = null, nth = 0, a = doc.activeElement;
    Object.keys(twins).forEach(function (k) { if (twins[k].indexOf(a) >= 0) { focused = k; nth = twins[k].indexOf(a); } });
    if (doc.body) {
      doc.body.classList.toggle("phone", phone());
      doc.body.classList.toggle("dead", !!(view && view.trouble.dead));
    }
    paint(0);
    var head = view ? headExtra() : 0;
    if (head) paint(head);                     /* SPEC-0692: a card head wraps: room for it */
    if (view) fitDock();
    /* the triggers of an open list preview are registered again by fill() */
    if (pv.shown) {
      fill(true);
      if (pv.shown) { mark(true); place(); }
    }
    if (focused && triggers[focused] && !(pv.shown && $("h-pv").contains(doc.activeElement))) {
      pv.quiet = true;
      (twins[focused][nth] || triggers[focused]).focus({ preventScroll: true });
      pv.quiet = false;
    }
  }

  /* a preview that is being used stays */
  function pin() {
    if (!pv.shown || pv.pinned) return;
    stopTimer();
    pv.pinned = true;
    $("h-pv").classList.add("pin");
    $("h-veil").classList.add("show");
  }

  var box = $("h-pv");
  if (box) {
    box.addEventListener("click", pin);
    box.addEventListener("focusin", pin);
    box.addEventListener("mouseenter", function () { if (!pv.pinned) stopTimer(); });
    box.addEventListener("mouseleave", function () { if (!pv.pinned) later(function () { close(false); }); });
    doc.addEventListener("keydown", function (e) { if (e.key === "Escape") close(true); });
    /* in the capture phase: the clicked node is still in place */
    doc.addEventListener("click", function (e) {
      if (!pv.pinned || box.contains(e.target)) return;
      for (var n = e.target; n; n = n.parentNode) {
        if (n.getAttribute && n.getAttribute("data-pv") !== null) return;
        if (n.classList && n.classList.contains("picview")) return;      /* SPEC-1005: the picture popup */
      }
      close(false);
    }, true);
  }

  return {
    /* opts: {conn, gone: {id: true}, sinceMs, asOf: the data's clock time or null,
       updating: a marked document's build time or null, held: it is `held`, not `restored`} */
    update: function (snap, opts) {
      last = opts;
      last.lost = opts.conn === "stale" ? "stale" : opts.conn === "error" ? "offline" : opts.conn === "denied" ? "denied" : null;
      view = snap ? homeView(snap, opts) : null;
      var o = snap && snap.ordering;
      if (o && !isErr(o)) {             /* an answered card that left the document is forgotten */
        var open_ = {};
        list(o.suggestions).concat(list(o.changes)).forEach(function (s) { open_[s.id] = true; });
        [sug.done, sug.err].forEach(function (kept) {
          Object.keys(kept).forEach(function (id) { if (!open_[id]) delete kept[id]; });
        });
      }
      var s = snap && snap.work;
      if (s && !isErr(s)) {             /* SPEC-0870: a handled row that left the document */
        var there = {};
        list(s.suggestions).forEach(function (e) { there[e.key] = true; });
        [work.done, work.err].forEach(function (kept) {
          Object.keys(kept).forEach(function (key) { if (!there[key]) delete kept[key]; });
        });
      }
      draw();
    },
    redraw: function () { draw(); },
    tick: function () { pageTicks.concat(pvTicks).forEach(function (f) { f(); }); },
    open: open,
    close: close,
    view: function () { return view; }
  };
}

var api = { homeView: homeView, gridLayout: gridLayout, dockLayout: dockLayout, cardModel: cardModel,
  queueWaits: queueWaits, foldCalm: foldCalm, troubleModel: troubleModel, configWords: configWords, tempWords: tempWords, previewModel: previewModel,
  createHome: createHome, dur: dur, rowsBelow: rowsBelow, shortId: shortId,
  idleWords: idleWords, UPDATING: UPDATING, develops: develops, nwUpdating: nwUpdating, absenceWords: absenceWords,
  WORDS: WORDS, pendingUpdate: pendingUpdate, UPDATE_PENDING: UPDATE_PENDING };
if (typeof window !== "undefined") window.nwHome = api;
else module.exports = api;
})();
