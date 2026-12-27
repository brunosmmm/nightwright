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

/* the two parts in separate `nowrap` spans: a line breaks only between them */
function nameNode(doc, identity, fallback, tag) {
  var out = doc.createElement(tag || "b"), all = parts(identity, fallback);
  out.classList.add("nm");
  all.forEach(function (text, i) {
    if (i) out.appendChild(doc.createTextNode(" "));
    var span = doc.createElement("span");
    span.classList.add("np");
    span.textContent = text + (i < all.length - 1 ? " /" : "");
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

var api = { has: has, workName: workName, nameNode: nameNode, tagNode: tagNode,
            landsText: landsText, noTimeText: noTimeText };
if (typeof window !== "undefined") window.nwNames = api;
if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
