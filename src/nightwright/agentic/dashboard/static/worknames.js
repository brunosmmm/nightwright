/* SPEC-0692: one project tag and one name for a piece of work, from the `identity` the server
   puts on a row. The pages never join ids themselves. `workName` gives what
   `worknames.work_name` gives. */
(function () {
"use strict";

var NO_VALUE = [null, undefined, "", "\u2014", "?", "none", "not recorded", "conflict"];
function has(v) { return NO_VALUE.indexOf(v) < 0; }

/* idea first, saying which number is missing; a merge or a repair keeps `fallback` */
function parts(identity, fallback) {
  var id = identity || {};
  if (id.kind === "merge" || id.kind === "repair") return [String(fallback || "")];
  return [has(id.idea_id) ? String(id.idea_id) : "no idea",
          has(id.spec_id) ? String(id.spec_id) : "no spec yet"];
}
function workName(identity, fallback) { return parts(identity, fallback).join(" / "); }

/* SPEC-0789: an idea id drawn from an id field leads to the idea; other words stay text */
var IDEA_ID = /^IDEA-\d+$/;
function ideaLink(doc, id) {
  if (!IDEA_ID.test(String(id))) return doc.createTextNode(String(id));
  var a = doc.createElement("a");
  a.classList.add("idea-ref");
  a.href = "#/ideas/" + id;
  a.textContent = String(id);
  return a;
}

/* SPEC-0869: a new user's first step, its line and its commands; null without one (or for a
   section in error) */
function firstStep(doc, step) {
  if (!step || typeof step.text !== "string" || !Array.isArray(step.commands)) return null;
  var box = doc.createElement("div");
  box.classList.add("first-step");
  var line = doc.createElement("span");
  line.textContent = step.text;
  box.appendChild(line);
  step.commands.forEach(function (c) {
    var code = doc.createElement("code");
    code.textContent = String(c);
    box.appendChild(code);
  });
  return box;
}

/* the two parts in separate `nowrap` spans: a line breaks only between them. `link`: the idea
   part is a link; never pass it for a name inside another control */
function nameNode(doc, identity, fallback, tag, link) {
  var out = doc.createElement(tag || "b"), all = parts(identity, fallback);
  out.classList.add("nm");
  all.forEach(function (text, i) {
    if (i) out.appendChild(doc.createTextNode(" "));
    var span = doc.createElement("span");
    span.classList.add("np");
    var sep = i < all.length - 1 ? " /" : "";
    if (link && i === 0 && all.length > 1 && IDEA_ID.test(text)) {
      span.appendChild(ideaLink(doc, text));
      span.appendChild(doc.createTextNode(sep));
    } else span.textContent = text + sep;
    out.appendChild(span);
  });
  return out;
}

/* the full project name, filled with its stored color; grey without a slot */
function tagNode(doc, project, slots) {
  var out = doc.createElement("span"), known = has(project);
  var slot = known && slots && Object.prototype.hasOwnProperty.call(slots, project) ? slots[project] : null;
  out.classList.add("pj");
  if (slot >= 1 && slot <= 8) out.classList.add("pj-s" + slot);
  out.textContent = known ? String(project) : "no project";
  return out;
}

/* SPEC-0777: the words of a row's `forecast` */
function hm(ts) {
  var d = new Date(typeof ts === "string" ? ts : NaN);
  if (isNaN(d.getTime())) return null;
  return [d.getHours(), d.getMinutes()].map(function (n) { return (n < 10 ? "0" : "") + n; }).join(":");
}
/* `HH:MM to HH:MM` in the viewer's time; null without both bounds */
function landsText(forecast) {
  var low = forecast ? hm(forecast.low) : null, high = forecast ? hm(forecast.high) : null;
  return low && high ? low + " to " + high : null;
}
var NO_TIME = {
  parked: "it is parked",
  held: "it is held",
  blocker_not_scheduled: "it waits for work that is not queued",
  no_slot: "no campaign slot frees up for it",
  too_little_history: "too few past campaigns to judge by",
  main_red_beyond_history: "main has been red longer than usual",
  runner_not_running: "no runner is running"
};
/* why there is no time; null when the forecast does not say */
function noTimeText(forecast) {
  var why = forecast ? forecast.no_time : null;
  if (!why) return null;
  if (why.reason === "blocker_no_time") {
    return why.parked === true ? "something ahead of it is parked" : "something ahead of it has no time yet";
  }
  return Object.prototype.hasOwnProperty.call(NO_TIME, why.reason) ? NO_TIME[why.reason] : why.text || null;
}

/* why the landing time last changed; a code whose text names ids or CLI output has words here */
var CHANGED = {
  blockers_changed: "what it waits for changed",
  blocker_moved: "something it waits for moved",
  estimate_lost: "the time was lost",
  estimate_appeared: "there is a time now",
  no_time_changed: "the reason for no time changed"
};
function two(n) { return (n < 10 ? "0" : "") + n; }
function changedText(changed, now) {
  var reasons = (changed && changed.reasons) || [], time = changed ? hm(changed.at) : null;
  if (!reasons.length || !time) return null;
  var at = new Date(changed.at);
  var day = at.toDateString() === new Date(now).toDateString() ? "" : two(at.getMonth() + 1) + "-" + two(at.getDate()) + " ";
  return "Changed " + day + time + ": " + reasons.map(function (r) {
    return Object.prototype.hasOwnProperty.call(CHANGED, r.code) ? CHANGED[r.code] : r.text;
  }).join(", ");
}
/* how past forecasts of this project did */
function pastText(accuracy, project) {
  var all = (accuracy && accuracy.projects) || {};
  var s = Object.prototype.hasOwnProperty.call(all, project) ? all[project] : null;
  if (!s || !s.compared || typeof s.median_abs_error_s !== "number") return null;
  var m = Math.round(s.median_abs_error_s / 60);
  return "Past forecasts: " + s.within + " of " + s.compared + " in range, typically " +
    (m >= 60 ? Math.floor(m / 60) + "h" + two(m % 60) + "m" : m + "m") + " off";
}

/* SPEC-0794: the words of a waiting cause; parked time has none and is never listed */
var WAIT_WORDS = {
  dependency: "for other work",
  campaign_slot: "for a free slot",
  gate_slot: "for a test slot",
  runner_restart: "for a runner restart",
  merge_held: "for main to be green",
  usage_limit: "usage limit",
  between_steps: "between steps",
  not_recorded: "with no record of why",
  temp_space: "for temporary space",
  other: "for another reason"
};
/* `[words, seconds]` of the causes from 30 seconds on, the longest first. SPEC-0872: with
   `limits` (`{backend: seconds}`) there is one entry per limited backend, worded by `labels`. */
function waitCauses(causes, limits, labels) {
  var all = causes || {}, backends = Object.keys(limits || {});
  var rows = Object.keys(all).filter(function (k) {
    return Object.prototype.hasOwnProperty.call(WAIT_WORDS, k) && !(k === "usage_limit" && backends.length);
  }).map(function (k) { return [WAIT_WORDS[k], all[k]]; });
  backends.forEach(function (b) {
    rows.push([(labels || {})[b] || "usage limit (" + b + ")", limits[b]]);
  });
  return rows.filter(function (r) { return r[1] >= 30; }).sort(function (a, b) { return b[1] - a[1]; });
}
/* `under 1m`, `16m` or `1h 5m` */
function waitDur(s) {
  var m = Math.round(s / 60);
  return m < 1 ? "under 1m" : m < 60 ? m + "m" : Math.floor(m / 60) + "h " + (m % 60) + "m";
}

/* SPEC-0910: time added up over items is said as the average number of items over `period`, and
   a part of it as a share. `itemsWords` is only asked for `summed > 0`. */
function itemsWords(summed, period) {
  var avg = summed / period;
  if (avg < 1) return "less than one item";
  var n = Math.round(avg);
  return "about " + n + (n === 1 ? " item" : " items");
}
/* whole percents by largest remainder, adding up to 100; a tie goes to the earlier value */
function shares(values) {
  var total = values.reduce(function (s, v) { return s + v; }, 0);
  if (!(total > 0)) return values.map(function () { return 0; });
  var rest = values.map(function (v) { return v * 100 % total; });
  var out = values.map(function (v, i) { return Math.round((v * 100 - rest[i]) / total); });
  var left = 100 - out.reduce(function (s, v) { return s + v; }, 0);
  rest.map(function (r, i) { return i; })
    .sort(function (a, b) { return rest[b] - rest[a] || a - b; })
    .slice(0, left).forEach(function (i) { out[i] += 1; });
  return out;
}
/* a share of a `value` above zero is never written as none of it */
function shareText(value, percent) { return value > 0 && !percent ? "under 1%" : percent + "%"; }

var api = { has: has, workName: workName, nameNode: nameNode, tagNode: tagNode,
            ideaLink: ideaLink, firstStep: firstStep,
            waitCauses: waitCauses, waitDur: waitDur,
            itemsWords: itemsWords, shares: shares, shareText: shareText,
            landsText: landsText, noTimeText: noTimeText,
            changedText: changedText, pastText: pastText, hm: hm };
if (typeof window !== "undefined") window.nwNames = api;
if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
