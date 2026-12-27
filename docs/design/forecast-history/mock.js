"use strict";
/* Mockup only: the page's requests answered from the captured data, with sample change reasons and
   accuracy figures where the capture has none. */
(function () {
  var D = window.MOCK_DATA;
  var now = Date.parse(D.snapshot.generated_at);
  /* every row's `forecast`, wherever the document holds it */
  function rows(node, out) {
    if (!node || typeof node !== "object") return out;
    Object.keys(node).forEach(function (k) {
      var v = node[k];
      if (k === "forecast" && v && "no_time" in v) out.push({ row: node, f: v });
      else rows(v, out);
    });
    return out;
  }
  var docs = [D.snapshot, D.roadmap], found = rows(docs, []);
  docs.forEach(function (d) { delete d.held; delete d.saved_at; });   /* a capture taken just after a restart */
  if (!found.some(function (x) { return x.f.changed; })) {
    var samples = [[{ code: "sent_back", text: "sent back to build" }],
                   [{ code: "queue_order", text: "the queue ahead of it changed" },
                    { code: "blocker_moved", text: "" }]];
    found.forEach(function (x, i) {
      x.f.changed = { at: new Date(now - (i % 2 ? 26 * 3600e3 : 9 * 60e3)).toISOString(), reasons: samples[i % 2] };
    });
  }
  docs.forEach(function (d) {
    if (d.forecast && d.forecast.accuracy) return;
    var projects = {};
    found.forEach(function (x) { projects[x.row.project] = { compared: 8, within: 7, median_abs_error_s: 720 }; });
    d.forecast = d.forecast || {};
    d.forecast.accuracy = { projects: projects };
  });
  window.fetch = function (u) {
    var body = /^\/api\/snapshot/.test(u) ? D.snapshot : /^\/api\/roadmap$/.test(u) ? D.roadmap : null;
    return Promise.resolve(new Response(JSON.stringify(body || { error: "not in the mockup" }),
      { status: body ? 200 : 404, headers: { "Content-Type": "application/json" } }));
  };
  Date.now = function () { return now + 2000; };
})();
