"use strict";
/* Mockup only: data and helpers that the patched pages read as window.TOM. */
(function () {
  var D = window.MOCK_DATA;
  var WORDS = { dependency: "for other work", campaign_slot: "for a free slot", gate_slot: "for a test slot",
                runner_restart: "for a runner restart", merge_held: "for main to be green", other: "between steps" };
  var land = {};
  D.forecast.campaigns.forEach(function (c) { land[c.campaign] = c.forecast; });
  function hm(ts) { return String(ts).slice(11, 16); }
  function dur(s) {
    var m = Math.round(s / 60);
    return m < 1 ? "under 1m" : m < 60 ? m + "m" : Math.floor(m / 60) + "h " + (m % 60) + "m";
  }
  function lands(cid) { var f = land[cid]; return f && f.low ? "lands " + hm(f.low) + " to " + hm(f.high) : null; }
  function noTime(cid) {
    var f = land[cid], why = f && f.no_time;
    if (!f || f.low) return null;
    return typeof why === "string" ? why : why && (why.reason || why.text) || "Something ahead of it is parked";
  }
  /* seconds inside today, by project */
  var now = Date.parse(D.snapshot.generated_at), day = Date.parse(D.snapshot.generated_at.slice(0, 11) + "00:00:00" + D.snapshot.generated_at.slice(19).replace(/^\.\d+/, ""));
  function today() {
    var by = {};
    Object.keys(D.waits).forEach(function (cid) {
      var w = D.waits[cid];
      if (!w) return;
      var p = by[w.project] || (by[w.project] = { work: 0, wait: 0, turn: 0, causes: {} });
      w.segments.forEach(function (s) {
        var a = Math.max(day, Date.parse(s.start)), b = Math.min(now, s.end ? Date.parse(s.end) : now);
        if (!(b > a) || s.cause === "parked" || s.kind === "parked") return;
        if (s.kind === "work") p.work += (b - a) / 1000;
        else if (s.cause === "dependency") p.turn += (b - a) / 1000;
        else { p.wait += (b - a) / 1000; p.causes[s.cause] = (p.causes[s.cause] || 0) + (b - a) / 1000; }
      });
    });
    return by;
  }
  function causes(c) {
    return Object.keys(c).filter(function (k) { return c[k] >= 30 && WORDS[k]; })
      .sort(function (a, b) { return c[b] - c[a]; }).map(function (k) { return [WORDS[k], c[k]]; });
  }
  /* order suggestions, and an order set by hand: only in this page's memory */
  var said = {}, order = null, moves = [];
  function suggestions() { return D.order.suggestions.filter(function (s) { return !said[s.id]; }); }
  function answer(s, what) { said[s.id] = what; }
  function sorted(rows) {
    if (order) rows.sort(function (a, b) { return order.indexOf(a.campaign) - order.indexOf(b.campaign); });
    rows.forEach(function (r, i) { r.pos = i + 1; });
    return rows;
  }
  function move(rows, cid, pos) {
    var now_ = rows.map(function (r) { return r.campaign; }), from = now_.indexOf(cid);
    if (from < 0 || from === pos - 1) return;
    moves = moves.concat([{ campaign: cid, from: from + 1, before: order }]);
    order = now_.slice();
    order.splice(from, 1);
    order.splice(pos - 1, 0, cid);
  }
  window.TOM = { lands: lands, noTime: noTime, waits: D.waits, today: today, causes: causes, dur: dur,
                 suggestions: suggestions, answer: answer, sorted: sorted, move: move, moves: function () { return moves; },
                 undo: function () { var m = moves.pop(); order = m ? m.before : null; }, reset: function () { moves = []; order = null; } };
  /* the page's own requests, answered from the captured data */
  window.fetch = function (u) {
    var body = /^\/api\/snapshot/.test(u) ? D.snapshot : /^\/api\/roadmap$/.test(u) ? D.roadmap :
      /^\/api\/campaigns\/[^/]+$/.test(u) ? D.run : null;
    return Promise.resolve(body ? new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } })
      : new Response("{\"error\":\"not in the mockup\"}", { status: 404, headers: { "Content-Type": "application/json" } }));
  };
  var realNow = Date.now(), base = now + 2000;
  Date.now = function () { return base; };
  void realNow;
})();
