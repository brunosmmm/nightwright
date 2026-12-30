/* SPEC-0657: the opened item of the findings pane. `itemModel(doc, item)` turns the campaign
   document into plain data (no DOM), or null when the item is gone; `renderItem(document, model,
   ui)` builds its head and body. Campaign text goes in through textContent and createTextNode
   only; bar places are set through CSSOM (the CSP allows no inline styling). */
(function () {
  "use strict";

  var web = typeof window !== "undefined";
  var run = web ? window.nwRun : require("./runpage.js");
  var panels = web ? window.nwPanels : require("./runpanels.js");
  var names = web ? window.nwNames : require("./worknames.js");

  var OUTCOME = { done: ["✓ done", "ok"], partial: ["◐ partly done", null], blocked: ["✗ blocked", "fail"] };
  var COVER = { covered: ["✓", "covered"], partial: ["◐", "partly"], none: ["◐", "not"] };
  var NOT_RUN = {
    gate_triage: "Runs when a gate fails, to work out why.",
    gate_clean: "No gate failed in this round.",
    gate_lost: "No triage is recorded for this round.",
    review_triage: "The triager sorts small findings into fix now, later and waived. It had nothing to sort in this round.",
    divergence: "Steps in when fix rounds keep raising new problems instead of settling. It was not needed here.",
    spec_review: "No spec review is recorded for this campaign.",
    spec_given: "The spec was accepted before this campaign started."
  };

  function list(v) { return Array.isArray(v) ? v : []; }
  function num(v) { return typeof v === "number" && isFinite(v) ? v : null; }
  function at(ts) { var t = Date.parse(ts); return isNaN(t) ? null : t; }
  function sum(a) { return a.reduce(function (x, y) { return x + y; }, 0); }
  function byTime(items, field) {
    return list(items).slice().sort(function (a, b) {
      return (at(a[field || "ts"]) || 0) - (at(b[field || "ts"]) || 0) || (a.seq || 0) - (b.seq || 0);
    });
  }
  function latest(items, field) { var s = byTime(items, field); return s.length ? s[s.length - 1] : null; }
  function words(s) { return run.words(s); }
  function capital(s) { return String(s).charAt(0).toUpperCase() + String(s).slice(1); }
  var SAID = { approve: "✓ approved", revise: "↩ asked for changes", fix: "↩ asked for a fix" };
  function said(v, none) { return SAID[v] || words(v || none); }
  function short(sha) { return String(sha || "").slice(0, 8); }
  function money(runs, unknown) {
    var known = runs.map(function (r) { return num(r.cost_usd); }).filter(function (c) { return c !== null; });
    return known.length ? "$" + sum(known).toFixed(2) : unknown || "cost unknown";
  }
  function clockOf(ts) {
    var d = new Date(ts), p = function (n) { return (n < 10 ? "0" : "") + n; };
    return at(ts) === null ? "" : p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function secondsOf(visits) {
    return sum(visits.map(function (v) { return Math.max(0, ((at(v.end) || 0) - (at(v.start) || 0)) / 1000); }));
  }
  function inside(visits, ts) {
    var t = at(ts);
    return t !== null && visits.some(function (v) { return t >= at(v.start) && t <= at(v.end); });
  }
  function tile(v, l, tone) { return { v: String(v), l: l, tone: tone || null }; }
  function tiles(items) { return { t: "tiles", tiles: items.filter(Boolean) }; }
  function timeTile(seconds, label) { return tile(run.dur(seconds), label || "working"); }
  function costTile(runs) {
    var v = money(runs, "?");
    return tile(v, v === "?" ? "cost not recorded" : "spent");
  }
  function note(text, cls) { return { t: "note", text: text, cls: cls === undefined ? "muted" : cls }; }

  /* ---- what the views share ---- */

  function context(doc) {
    var facts = run.good(doc.facts) ? doc.facts : {};
    var flow = run.good(doc.flow) ? doc.flow : {};
    var pane = panels.paneModel(doc);
    var rows = [];
    pane.groups.forEach(function (g) { rows = rows.concat(g.rows); });
    var c = { doc: doc, facts: facts, flow: flow, pane: pane, rows: rows, byId: run.runsById(doc),
              nodeOf: flow.run_nodes || {}, found: list(flow.findings),
              art: run.good(doc.artifacts) ? doc.artifacts : null,
              rounds: run.good(doc.facts) ? run.roundNumbers(doc.facts) : [] };
    c.visits = function (phase, round) {
      return list(facts.visits).filter(function (v) {
        return v.phase === phase && (round === undefined || v.round === round);
      });
    };
    c.runs = function (visits, keep) {
      var seen = [], out = [];
      visits.forEach(function (v) {
        list(v.runs).forEach(function (id) {
          if (seen.indexOf(id) >= 0) return;
          seen.push(id);
          var r = c.byId[id] || { run: id };
          if (!keep || keep(r, c.nodeOf[id])) out.push(r);
        });
      });
      return out;
    };
    c.rowsFor = function (keys) { return rows.filter(function (r) { return keys.indexOf(r.key) >= 0; }); };
    c.keys = function (keep) { return c.found.filter(keep).map(function (f) { return f.key; }); };
    return c;
  }

  function findingsBlock(h, rows, reasons) { return { t: "findings", h: h, rows: rows, reasons: reasons || null }; }

  var ICON = { commit: "●", park: "‖", resume: "▶", close: "✓", followups: "+", gate: "✓", finding: "!", decision: "◆", note: "…" };
  /* SPEC-0672: the run facts' cleaned lines; a document without them is built from the events */
  function steps(c, visits, h, kinds) {
    if (!c.facts.steps) return factSteps(c, visits, h);
    var out = list(c.facts.steps).filter(function (s) {
      return inside(visits, s.ts) && (kinds ? kinds.indexOf(s.kind) >= 0 : s.kind !== "gate");
    }).map(function (s) {
      var warn = s.warn === true;
      return { icon: ICON[s.kind] || "·", tone: warn ? "warn" : s.kind === "close" ? "good" : null,
               text: s.text, detail: s.detail || "", ts: s.ts, seq: s.seq };
    });
    return { t: "steps", h: h || "What happened", steps: out };      /* the story's order */
  }

  /* the visits of one time-chart row in a round, waiting included (the mockup's segments) */
  function shownVisits(c, row, round) {
    var out = [];
    panels.chartModel(c.doc).bars.forEach(function (b) {
      if (b.row === row && !b.parked && (round === undefined || b.round === round)) out = out.concat(b.visits);
    });
    return out;
  }

  function factSteps(c, visits, h) {
    var out = [], f = c.facts;
    function add(events, make) {
      list(events).forEach(function (e) {
        if (!inside(visits, e.ts)) return;
        var s = make(e);
        s.ts = e.ts;
        s.seq = e.seq;
        out.push(s);
      });
    }
    add(f.parks, parkStep);
    add(f.resumes, resumeStep);
    add(f.commits, function (e) {
      return { icon: "●", text: "Commit " + [short(e.sha), e.subject].filter(Boolean).join(" ") };
    });
    add(f.closes, closeStep);
    var filed = {};                          /* one step an idea, not one a finding */
    add(list(f.followups).filter(function (e) {
      if (!inside(visits, e.ts) || filed[e.idea_id]) return false;
      filed[e.idea_id] = true;
      return true;
    }), function (e) {
      return { icon: "+", text: "Follow-up filed: " + (e.idea_id || "no id"), idea: e.idea_id };
    });
    add(f.gates, function (e) {
      var bad = e.ok === false;
      return { icon: bad ? "✗" : "✓", tone: bad ? "bad" : "good", text: bad ? "Gates failed" : "Gates passed",
               detail: list(e.checks).filter(function (k) { return k.result !== "pass"; })
                 .map(function (k) { return k.name; }).join(", ") };
    });
    return { t: "steps", h: h || "What happened", steps: byTime(out) };
  }

  function parkStep(e) {
    return { icon: "⏸", tone: "warn", text: "Parked" + (e.reason ? ": " + words(e.reason) : ""), detail: e.detail || "" };
  }
  function resumeStep(e) {
    return { icon: "▶", text: "Resumed" + (e.by ? " by " + e.by : "") + (e.to ? " to " + e.to : ""), detail: e.note || "" };
  }
  function closeStep(e) {
    var red = e.red_allowed;
    return { icon: "✓", tone: "good", text: "Closed" + (e.mode ? ", " + words(e.mode) : ""),
             detail: [short(e.merged_sha), e.pr_url,
                      red && "merged while main was red (episode " + red.episode + "): " + red.why]
               .filter(Boolean).join(" ") };
  }

  /* a bar per round, with two or more rounds; `value(n)` is `{value, text, tone}` or null */
  function perRound(c, h, shown, value, target) {
    var rows = c.rounds.map(function (n) {
      var v = value(n);
      return v && { name: "Round " + n, value: v.value, text: v.text, tone: v.tone || null, cur: n === shown,
                    round: n, target: target(n) };
    }).filter(Boolean);
    return { t: "bars", h: h, rows: c.rounds.length > 1 ? rows : [] };
  }

  function stageRounds(c, h, phase, shown, box) {
    return perRound(c, h, shown, function (n) {
      var visits = shownVisits(c, phase, n);
      var s = secondsOf(visits);
      return visits.length ? { value: s, text: run.dur(s) } : null;
    }, function (n) { return { type: "box", id: box, round: n }; });
  }

  function agents(runs) {
    var timed = runs.filter(function (r) { return at(r.started_at) !== null; });
    var start = Math.min.apply(null, timed.map(function (r) { return at(r.started_at); }));
    var end = Math.max.apply(null, timed.map(function (r) { return at(r.started_at) + (num(r.duration_s) || 0) * 1000; }));
    var span = Math.max(1, end - start);
    return { t: "agents", h: "Agents", rows: runs.map(function (r) {
      var from = at(r.started_at) === null ? 0 : (at(r.started_at) - start) / span;
      var took = num(r.duration_s);
      return { name: run.personaName(r.persona) || capital(words(r.run)), start: from,
               width: Math.min(1 - from, took === null ? 0 : took * 1000 / span), bad: r.timed_out === true,
               text: [took === null ? r.status : run.dur(took), money([r])].filter(Boolean).join(" ") };
    }) };
  }

  /* one block a gate run; a re-gate of the final checks says so */
  function checks(c, gates) {
    var closing = c.visits("close");
    return byTime(gates).map(function (g, i) {
      var mine = list(g.checks);
      function row(k) {
        var ok = k.result === "pass", took = num(k.seconds);
        return { name: (ok ? "✓ " : "✗ ") + k.name, value: took || 0, tone: ok ? null : "fail",
                 text: [took === null ? null : run.dur(took), ok ? null : words(k.result)].filter(Boolean).join(" · "),
                 error: ok ? "" : k.error || "" };
      }
      var failed = mine.filter(function (k) { return k.result !== "pass"; });
      var passed = mine.filter(function (k) { return k.result === "pass"; });
      return { t: "bars", h: inside(closing, g.ts) ? "Final checks after the rebase" : "Checks",
               rows: failed.concat(passed).map(row) };
    });
  }

  function gauge(c, n) {
    var review = run.good(c.doc.facts) ? reviewOf(c, n) : null;
    if (!review || num(review.score) === null || num(review.pass_score) === null) return { t: "gauge" };
    return { t: "gauge", score: review.score, pass: review.pass_score, ok: review.score >= review.pass_score };
  }

  function reviewOf(c, n) {
    return list(c.facts.rounds).filter(function (r) { return r.loop === n; }).pop() || null;
  }

  function criteria(packet) {
    var all = list(packet && packet.acs);
    var covered = all.filter(function (a) { return a.coverage === "covered"; }).length;
    var known = all.some(function (a) { return !!COVER[a.coverage]; });
    return { t: "acs", h: "Acceptance criteria",
             sum: known ? covered + " covered, " + (all.length - covered) + " not fully" : "",
             acs: all.map(function (a) {
      var how = COVER[a.coverage] || ["?", "unknown"];
      return { n: String(a.id).replace(/^AC/, ""), icon: how[0], word: how[1], text: a.text || "" };
    }) };
  }

  function stack(h, parts) {
    var shown = parts.filter(function (p) { return p.n > 0; });
    return { t: "stack", h: h, parts: shown };
  }
  function part(label, n, cls) { return { label: label, n: num(n) || 0, cls: cls }; }

  /* what the ledger and the artifacts directory say is wrong with a round's files */
  function artNotes(c, m, box) {
    var lp = m.entry, out = [];
    list(c.art && c.art.gaps).forEach(function (g) {
      out.push(note("ledger incomplete, a follow-up, verdict or reuse may be missing: " + g, "msg err"));
    });
    if (!lp) {
      out.push(note("artifacts " + m.why, "muted art-none"));
      var said = box.lines.filter(Boolean).join(" · ");
      if (said && said !== m.why) out.push(note(said, ""));
      return out;
    }
    if (lp.overwritten) out.push(note("overwritten: this loop number was reused, only the latest files are shown", "msg err"));
    if (lp.collation && lp.collation.status === "failed") out.push(note("collation failed: every finding stayed in scope", "msg err"));
    if (lp.collation && lp.collation.status === "skipped") out.push(note("collation skipped: there was no finding"));
    list(lp.unreadable).forEach(function (n) { out.push(note(n + " unreadable", "msg err")); });
    return out;
  }

  /* ---- the step views ---- */

  function implementView(c, round, visits, runs) {
    var mine = runs.filter(function (r) { return c.nodeOf[r.run] === "implement" || r.persona === "implementer"; });
    var last = latest(mine, "started_at");
    var late = last && last.timed_out === true ? last : null;
    var how = last && !late ? { done: tile("✓", "done", "ok"), partial: tile("◐", "partly done"),
                                blocked: tile("✗", "blocked", "fail") }[last.verdict_status] : null;
    var commits = byTime(c.facts.commits).filter(function (e) { return !!e.sha && inside(visits, e.ts) &&
      /* a commit made as the stage began is the stage before's (the spec's acceptance) */
      !visits.some(function (v) {                /* not a merged wait's: the implementer's own lands there */
        return v.phase === "implement" && Math.abs(Date.parse(e.ts) - Date.parse(v.start)) <= 2000;
      }); });
    var limit = late && num(late.duration_s) !== null ? "the " + Math.round(late.duration_s / 60) + " minute" : "its time";
    return [
      tiles([late ? tile(run.dur(secondsOf(visits)), "then timed out", "fail") : timeTile(secondsOf(visits)), costTile(mine), how]),
      late ? note("It hit " + limit + " limit. The work so far was saved and went on to the gates.", "it-call") : null,
      { t: "commits", h: commits.length > 1 ? "Commits" : "Commit", commits: commits.map(function (e) {
        return { sha: short(e.sha), subject: e.title || e.subject || "" };
      }) },
      stageRounds(c, "Implement in every round", "implement", round, "implement"),
      c.facts.steps ? steps(c, visits, null, ["note", "finding", "park", "resume"]) : null
    ];
  }

  function gatesView(c, round, visits) {
    var gates = list(c.facts.gates).filter(function (g) { return inside(visits, g.ts); });
    var last = latest(gates);
    return [tiles([last ? tile(last.ok ? "✓" : "✗", last.ok ? "passed" : "failed", last.ok ? "ok" : "fail") : null,
                   visits.length ? timeTile(secondsOf(visits), "with waiting") : null])]
      .concat(checks(c, gates), [stageRounds(c, "Gates in every round", "gate", round, "gates")]);
  }

  /* a score a round is drawn as columns */
  function scores(block) { block.columns = true; return block; }

  function reviewView(c, round, visits, runs) {
    return [
      gauge(c, round),
      scores(perRound(c, "Score in every round", round, function (n) {
        var r = reviewOf(c, n);
        return r && num(r.score) !== null ? { value: r.score, text: String(r.score), tone: r.passed === false ? "fail" : "ok" } : null;
      }, function (n) {
        var bar = panels.chartModel(c.doc).bars.filter(function (b) { return b.phase === "review" && b.round === n; })[0];
        return bar ? { type: "bar", key: bar.key } : null;
      })),
      agents(runs)
    ];
  }

  function reviewerView(c, m, box) {
    var n = m.round, persona = box.persona;
    function of(k) {
      var r = reviewOf(c, k);
      return list(r && r.reviewers).filter(function (x) { return x.persona === persona; })[0] || null;
    }
    var mine = c.runs(list(c.facts.visits).filter(function (v) { return v.round === n; }),
                      function (r) { return r.persona === persona; });
    var theirs = persona ? of(n) : null;
    var tone = theirs && theirs.verdict ? (theirs.verdict === "pass" ? "ok" : "fail") : null;
    var out = artNotes(c, m, box);
    if (!persona) return out;
    var rows = c.rowsFor(box.marks.map(function (x) { return x.key; }));
    var took = mine.map(function (r) { return num(r.duration_s); }).filter(function (s) { return s !== null; });
    return out.concat([
      tiles([theirs && theirs.verdict && num(theirs.score) !== null ?
               tile(theirs.score, tone === "ok" ? "passed" : "asked for fixes", tone) :
               m.entry ? tile(box.lines[0], "result") : null,      /* else the note above says it */
             took.length ? timeTile(sum(took), "reviewing") : null, mine.length ? costTile(mine) : null]),
      rows.length ? findingsBlock("Raised", rows) : note("Nothing raised"),
      scores(perRound(c, "Score in every round", n, function (k) {
        var r = of(k);
        return r && num(r.score) !== null ?
          { value: r.score, text: String(r.score), tone: r.verdict === "pass" ? "ok" : "fail" } : null;
      }, function (k) { return { type: "box", id: box.id, round: k }; }))
    ]);
  }

  function packetView(c, m, box) {
    var lp = m.entry, p = lp && lp.packet, out = artNotes(c, m, box);
    if (lp && !p) out.push(note("Packet: " + missing(lp, "packet")));
    if (!p) return out;
    var prior = p.prior || {}, total = (prior.open || 0) + (prior.fixed || 0) + (prior.waived || 0);
    return out.concat([
      criteria(p),
      total ? stack("Earlier findings handed over", [part("open", prior.open, "open"), part("fixed", prior.fixed, "ok"),
                                                     part("waived", prior.waived, "plain")]) :
        m.round === c.rounds[0] ? note("None, this is the first review.") : null
    ]);
  }

  function missing(lp, kind) {
    var bad = list(lp.unreadable).some(function (n) { return n.indexOf(kind + "-") === 0; });
    return bad ? "unreadable" : "not recorded";
  }

  function collatorView(c, m, box) {
    var lp = m.entry, coll = lp && lp.collation, n = m.round, out = artNotes(c, m, box);
    if (lp && !coll) out.push(note("Findings: " + missing(lp, "findings")));
    var came = c.rowsFor(c.keys(function (f) { return f.node === "reviewers" && list(f.loops).indexOf(n) >= 0; }));
    return out.concat([
      coll ? stack(coll.raised + (coll.raised === 1 ? " finding" : " findings") + " came in", [part("kept", coll.in_scope, "open"), part("merged", coll.merged, "plain"),
                                    part("out of scope", coll.out_of_scope, "plain")]) : null,
      gauge(c, n),
      findingsBlock("What came in", came),
      { t: "outs", h: "Out of scope", items: list(coll && coll.out).map(function (o) {
        return { title: o.title, sub: [run.personaName(o.persona), o.idea_id || "follow-up not filed"].filter(Boolean).join(" · "),
                 idea: o.idea_id };
      }) }
    ]);
  }

  function specView(c, shown) {
    var visits = shownVisits(c, "spec");
    var runs = c.runs(c.visits("spec"), function (r, node) { return node === "spec_write" || node === "spec_review"; });
    var drafts = runs.filter(function (r) { return c.nodeOf[r.run] === "spec_write"; }).length;
    var packets = list(c.art && c.art.loops).map(function (l) { return l.packet; }).filter(Boolean);
    /* the shown round's, as the mockup's, found by its reviewer runs */
    var entry = run.artifactsOf(c.doc, run.reviewOf(c.doc.facts, shown)).entry;
    var packet = entry && entry.packet || packets.pop();
    return [
      visits.length ? tiles([timeTile(secondsOf(visits), "to an accepted spec")].concat(drafts ?  /* none ran: nothing to cost */
        [costTile(runs), tile(drafts, drafts === 1 ? "draft" : "drafts")] : [])) : null,
      agents(runs),
      named(criteria(packet), "Acceptance criteria now"),
      findingsBlock("The spec review raised", c.rowsFor(c.keys(function (f) { return f.node === "spec_review"; })))
    ];
  }

  function named(block, h) { block.h = h; return block; }

  function runOf(c, event) { return event.run_id && c.byId[event.run_id] ? [c.byId[event.run_id]] : []; }

  function eventTiles(c, event, value, label, tone) {
    var mine = runOf(c, event), took = mine.length ? num(mine[0].duration_s) : null;
    return tiles([value ? tile(value, label, tone) : null, took === null ? null : timeTile(took),
                  mine.length ? costTile(mine) : null]);
  }

  function ranTiles(runs) {
    var took = runs.map(function (r) { return num(r.duration_s); }).filter(function (s) { return s !== null; });
    return runs.length ? tiles([took.length ? timeTile(sum(took)) : null, costTile(runs)]) : null;
  }

  /* with more than one review or triage, each is also a step */
  function each(c, events, h, say) {
    return { t: "steps", h: h, steps: events.length < 2 ? [] : events.map(function (e) {
      var mine = runOf(c, e), took = mine.length ? num(mine[0].duration_s) : null;
      return { icon: "●", text: say(e), detail: [clockOf(e.ts), took === null ? null : run.dur(took)]
        .filter(Boolean).join(" · ") };
    }) };
  }

  function specReviewView(c) {
    var all = byTime(c.facts.spec_reviews), last = all[all.length - 1];
    var raised = findingsBlock("Raised", c.rowsFor(c.keys(function (f) { return f.node === "spec_review"; })));
    if (!last) {
      var wrote = c.runs(c.visits("spec"), function (r, node) { return node === "spec_write"; }).length;
      return [note(wrote ? NOT_RUN.spec_review : NOT_RUN.spec_given, ""), raised];
    }
    var ok = last.verdict === "approve", theirs = runOf(c, last);
    var took = theirs.length ? num(theirs[0].duration_s) : null;
    return [tiles([tile(ok ? "✓" : "↩", ok ? "approved" : "asked for changes", ok ? "ok" : null),
                   took === null ? null : timeTile(took, "reviewing"), theirs.length ? costTile(theirs) : null]), raised,
            each(c, all, "Every review", function (e) { return said(e.verdict, "no verdict"); })];
  }

  function triagesOf(c, n, kind) {
    return byTime(c.facts.triages).filter(function (t) { return t.round === n && t.kind === kind; });
  }

  function gateTriageView(c, n, box) {
    var all = triagesOf(c, n, "gate"), last = all[all.length - 1];
    var visits = list(c.facts.visits).filter(function (v) { return v.round === n; });
    if (!last && box.runs.length) {          /* it ran; the ledger kept no verdict */
      return [ranTiles(box.runs), note(NOT_RUN.gate_triage + " " + NOT_RUN.gate_lost, "")];
    }
    if (!last) {
      var failed = list(c.facts.gates).some(function (g) {
        return inside(visits, g.ts) && (g.ok === false || list(g.checks).some(function (k) {
          return k.result === "fail" || k.result === "timeout";
        }));
      });
      return [note(NOT_RUN.gate_triage + " " + (failed ? NOT_RUN.gate_lost : NOT_RUN.gate_clean), "")];
    }
    var keys = list(last.fix_keys).concat(list(last.waive).map(function (w) { return w.key; }),
      c.keys(function (f) { return f.node === "gate_triage" && list(f.loops).indexOf(n) >= 0; }));
    var every = list(c.facts.visits);
    var shut = shownVisits(c, "close", n);
    var closing = shut.concat(     /* and the parks among them, as the mockup lists */
      every.filter(function (v) { return v.phase === "parked" && v.round === n; }));
    var happened = c.facts.steps ? steps(c, closing, null, ["finding", "park", "resume", "close"]) : steps(c, visits);
    happened.steps = happened.steps.filter(function (s) {  /* the park before closing is not closing's */
      return !(s.icon === ICON.park && shut.length && at(s.ts) < at(shut[0].start));
    });
    var ok = last.disposition === "fix";
    return [eventTiles(c, last, "↩", ok ? "asked for a fix" : words(last.disposition || "no disposition"), "fail"),
            findingsBlock("What it found", c.rowsFor(keys)),
            happened,
            each(c, all, "Every triage", function (e) { return said(e.disposition, "no disposition"); })];
  }

  function reviewTriageView(c, m, box) {
    var n = m.round, all = triagesOf(c, n, "review"), reasons = {};
    all.forEach(function (t) {
      list(t.waive).forEach(function (w) { if (w.key) reasons[w.key] = w.reason; });
    });
    /* review findings waived by anyone, whose highest round is this one */
    var waived = c.found.filter(function (f) {
      return f.node === "reviewers" && run.isWaived(f) && Math.max.apply(null, list(f.loops)) === n;
    });
    var order = [];                                     /* as the triages list what they waive */
    all.forEach(function (tr) { list(tr.waive).forEach(function (w) { if (w.key) order.push(w.key); }); });
    function place(r) { var i = order.indexOf(r.key); return i < 0 ? order.length : i; }
    var shown = c.rowsFor(waived.map(function (f) { return f.key; }).concat(Object.keys(reasons)))
      .sort(function (a, b) { return place(a) - place(b); });
    var said = {};
    shown.forEach(function (r) {
      said[r.key] = { who: reasons[r.key] !== undefined ? "triager" : r.waivedBy,
                      reason: reasons[r.key] || r.reason };
    });
    var rows = findingsBlock("Waived, and why", shown, said);
    rows.plain = true;
    if (!all.length && !box.runs.length) return [note(NOT_RUN.review_triage, ""), rows];
    var coll = m.entry && m.entry.collation;
    var total = coll ? num(coll.in_scope) : c.found.filter(function (f) {
      return f.node === "reviewers" && list(f.loops).indexOf(n) >= 0;
    }).length;
    /* SPEC-0688: what the triager sorted, an older ledger has only the waivers */
    function sorted(field, h) {
      var why = {};
      all.forEach(function (t) {
        list(t[field]).forEach(function (d) {
          if (d.key && !said[d.key]) why[d.key] = { who: "triager", reason: d.reason || "" };
        });
      });
      var block = findingsBlock(h, c.rowsFor(Object.keys(why)), why);
      block.plain = true;
      return block;
    }
    var now = sorted("fix_now", "Fix now, and why"), later = sorted("later", "Later, filed at close");
    var gone = shown.length + now.rows.length + later.rows.length;
    return [stack("", [now.rows.length ? part("fix now", now.rows.length, "open") : null,
                  later.rows.length ? part("later", later.rows.length, "plain") : null,
                  part("waived", shown.length, "ok"),
                  part("left standing", Math.max(0, (total || 0) - gone), "open")].filter(Boolean)),
            now.rows.length ? now : null, later.rows.length ? later : null, rows].filter(Boolean);
  }

  function divergenceView(c, n, box) {
    var all = triagesOf(c, n, "divergence"), last = all[all.length - 1];
    var seen = byTime(c.facts.divergences).filter(function (d) { return d.round === n; });
    if (!all.length && !seen.length && !box.runs.length) return [note(NOT_RUN.divergence, "")];
    var signals = seen.length ? list(seen[seen.length - 1].signals) : [];
    return [last ? eventTiles(c, last, words(last.disposition || "no disposition"), "decided") : ranTiles(box.runs),
            { t: "outs", h: "Signals", items: signals.map(function (s) { return { title: words(s), sub: "" }; }) },
            each(c, all, "Every decision", function (e) { return words(e.disposition || "no disposition"); })];
  }

  function closeView(c) {
    var visits = shownVisits(c, "close");
    var state = run.good(c.doc.state) ? c.doc.state.state : c.flow.state;
    var how = state === "MERGED" ? tile("✓", "merged", "ok") :
      state === "HANDED_OFF" ? tile("✓", "handed off", "ok") :
      state === "PARKED" ? tile("⏸", "parked", "fail") :
      state === "ABANDONED" ? tile("✗", "abandoned", "fail") : state ? tile("…", "running") : null;
    if (!visits.length) return [];
    var gates = list(c.facts.gates).filter(function (g) { return inside(visits, g.ts); });
    var said = steps(c, visits);
    /* the resume that ended a park is the park's line, not closing's, as the mockup has it */
    var waits = list(c.facts.visits).filter(function (v) { return v.phase === "parked"; })
      .map(function (v) { return Date.parse(v.end); });
    said.steps = said.steps.filter(function (s) { return s.icon !== ICON.resume || waits.indexOf(Date.parse(s.ts)) < 0; });
    return [tiles([how, timeTile(secondsOf(visits), "closing")])].concat(checks(c, gates), [said]);
  }

  /* ---- the items ---- */

  function model(kind, heading, blocks, more) {
    var out = { kind: kind, heading: heading, blocks: (blocks || []).filter(filled) };
    Object.keys(more || {}).forEach(function (k) { out[k] = more[k]; });
    return out;
  }

  /* a block with no content is left out, its heading too */
  function filled(b) {
    if (!b) return false;
    var items = { tiles: b.tiles, bars: b.rows, agents: b.rows, findings: b.rows, acs: b.acs, stack: b.parts,
                  steps: b.steps, outs: b.items, commits: b.commits, diff: b.files, files: b.files, life: b.steps,
                  fix: b.blocks, pics: b.t === "pics" && b.pics.concat(Object.keys(b.metadata)) };
    if (b.t === "gauge") return b.score !== undefined;
    if (items.hasOwnProperty(b.t)) return !!(items[b.t] && items[b.t].length);
    return !!b.text;
  }

  function findingModel(c, key) {
    if (!c.pane.ok) return model("finding", "Finding", []);
    var i = c.rows.map(function (r) { return r.key; }).indexOf(key);
    if (i < 0) return null;
    var r = c.rows[i], f = c.found.filter(function (x) { return x.key === key; })[0] || {};
    var n = c.rows.length, loops = r.loops;
    var top = loops.length ? Math.max.apply(null, loops) : null;
    var life = c.pane.rounds.length > 1 && f.node !== "spec_review" ? c.pane.rounds.map(function (k) {
      var there = loops.indexOf(k) >= 0, fixed = r.status === "fixed" && top !== null && k === top + 1;
      return { n: k, cls: there ? "there" : fixed ? "fixed" : "",
               word: there ? (k === Math.min.apply(null, loops) ? "raised" : "still there") : fixed ? "fixed" : "" };
    }) : [];
    var diffs = [];
    list(f.diffs).forEach(function (d) { diffs = diffs.concat(list(d.files)); });
    var fix = list(f.fix_blocks).slice();
    var named = diffs.slice();
    fix.forEach(function (b) { if (b.type === "diff") named = named.concat(list(b.files)); });
    var kept = r.attached ? { t: "pics", h: r.attached.files.length ? "Pictures" : "Metadata",
                              pics: r.attached.files, metadata: r.attached.metadata } : null;
    var files = r.files;
    if (files.length === 1 && named.some(function (d) { return d.name === files[0]; })) files = [];
    return model("finding", null, [
      { t: "title", text: r.title, sev: r.kind },
      { t: "sub", text: [words(r.severity), r.personas.length ? "from " + r.personas.map(run.personaName).join(" and ") : ""]
          .filter(Boolean).join(", "), status: r.status },
      { t: "life", steps: life },
      { t: "lead", text: f.lead || "" },
      { t: "why", text: f.rest || "" },
      kept,
      r.group === "waived" ? { t: "waive", text: r.reason || "no reason recorded", who: r.waivedBy } : null,
      { t: "diff", files: diffs },
      { t: "fix", blocks: fix },
      { t: "done", text: f.done_when || "", checked: r.status === "fixed" },
      { t: "files", files: files.map(function (p) { return { path: p, base: p.split("/").pop() || p }; }) },
      f.detail_cut ? note("The text was cut.") : null
    ], { nav: { index: i + 1, total: n, prev: c.rows[(i + n - 1) % n].key, next: c.rows[(i + 1) % n].key } });
  }

  function boxModel(c, item) {
    var m = run.runModel(c.doc, item.round);
    if (!m.ok) return model("box", words(item.id.replace(/^rev:/, "")), []);
    var box = m.round === item.round && m.boxes.filter(function (b) { return b.id === item.id; })[0];
    if (!box) return null;
    var n = m.round, id = box.id;
    var whole = id === "spec" || id === "close" || id === "spec_review";
    var named_ = { packet: "Review packet", close: "Closing", divergence: "Divergence check" }[id] ||
      (box.persona ? box.title + " reviewer" : box.name || box.title);
    var heading = capital(named_) + (n === null || whole || id === "divergence" ? "" : ", round " + n);
    var blocks;
    if (box.off && box.lines[0] === "not yet" && box.about) blocks = [note(box.about, ""), note("not yet")];
    else if (id.indexOf("rev:") === 0) blocks = reviewerView(c, m, box);
    else if (id === "spec") blocks = specView(c, m.round);
    else if (id === "spec_review") blocks = specReviewView(c);
    else if (id === "implement") {
      var vs = shownVisits(c, "implement", n);
      blocks = vs.length ? implementView(c, n, vs, c.runs(vs)) : [];
    } else if (id === "gates") blocks = gatesView(c, n, shownVisits(c, "gate", n));
    else if (id === "packet") blocks = packetView(c, m, box);
    else if (id === "collator") blocks = collatorView(c, m, box);
    else if (id === "gate_triage") blocks = gateTriageView(c, n, box);
    else if (id === "review_triage") blocks = reviewTriageView(c, m, box);
    else if (id === "divergence") blocks = divergenceView(c, n, box);
    else blocks = closeView(c);
    if (!blocks.filter(filled).length && box.lines[0]) blocks = [note(box.lines.filter(Boolean).join(" · "))];
    return model("box", heading, blocks);
  }

  function barModel(c, key) {
    var chart = panels.chartModel(c.doc);
    if (!chart.ok) return model("bar", "Time bar", []);
    var b = chart.bars.filter(function (x) { return x.key === key; })[0];
    if (!b) return null;
    var visits = b.visits, whole = b.row === "spec" || b.row === "close";
    var runs = c.runs(visits);
    var heading = whole && !b.parked ? (b.row === "spec" ? "Spec" : "Closing") : (b.parked ? "Parked" : b.stage) + ", round " + b.round;
    if (!b.parked && b.row === "close") return model("bar", heading, closeView(c));
    if (b.phase === "implement") return model("bar", heading, implementView(c, b.round, visits, runs));
    if (b.phase === "gate") return model("bar", heading, gatesView(c, b.round, visits));
    if (b.phase === "review") return model("bar", heading, reviewView(c, b.round, visits, runs));
    if (b.phase === "spec") return model("bar", heading, specView(c, b.round));
    if (b.parked) {
      var resumes = byTime(c.facts.resumes).filter(function (e) { return inside(visits, e.ts); });
      var happened;
      if (c.facts.steps) happened = steps(c, visits, null, ["park", "resume", "finding", "note", "decision"]);
      else happened = { t: "steps", h: "What happened",
                        steps: (b.park ? [parkStep(b.park)] : []).concat(resumes.map(resumeStep)) };
      var parkLine = b.park && c.facts.steps && list(c.facts.steps).filter(function (s) { return s.seq === b.park.seq; })[0];
      if (parkLine && !happened.steps.some(function (s) { return s.seq === parkLine.seq; })) {
        happened.steps.unshift({ icon: ICON.park, tone: "warn", text: parkLine.text, detail: "" });
      }
      happened.h = null;                                   /* the mockup lists them under the tiles */
      return model("bar", heading, [
        tiles([tile(b.duration, "parked"), resumes.length ? tile("▶", "then resumed", "ok") : tile("⏸", "not resumed yet")]),
        happened]);
    }
    return model("bar", heading, [tiles([tile(b.duration, "time")]), steps(c, visits)]);
  }

  function decisionModel(c, key) {
    var chart = panels.chartModel(c.doc);
    if (!chart.ok) return model("decision", "Decision", []);
    var d = chart.diamonds.filter(function (x) { return x.key === key; })[0];
    if (!d) return null;
    return model("decision", "Decision: " + d.kind, [
      { t: "sub", text: [d.time, d.kind, d.by].filter(Boolean).join(" · ") },
      { t: "text", text: d.text }]);
  }

  function itemModel(doc, item) {
    var c = context(doc);
    return item.type === "finding" ? findingModel(c, item.key) : item.type === "box" ? boxModel(c, item) :
      item.type === "bar" ? barModel(c, item.key) : decisionModel(c, item.key);
  }

  /* What a model says, for the page to redraw by. A bar's length and place move with the clock of
     an open visit while its words stay, so they are left out. */
  function wordsOf(m) {
    return JSON.stringify(m, function (k, v) {
      if (!v || (v.t !== "bars" && v.t !== "agents")) return v;
      return { t: v.t, h: v.h, rows: v.rows.map(function (r) {
        return [r.name, r.text, r.tone, r.cur, r.bad, r.error, r.round, r.target];
      }) };
    });
  }

  /* ---- the DOM ---- */

  /* `ui`: id (of the item), open (fold state, kept by the page), back(), go(key), row(row),
     pick(round, target), backLabel */
  function renderItem(doc, m, ui) {
    function el(tag, cls, text) {
      var e = doc.createElement(tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      if (text !== undefined) e.textContent = String(text);
      return e;
    }
    function put(parent) {
      for (var i = 1; i < arguments.length; i += 1) if (arguments[i]) parent.appendChild(arguments[i]);
      return parent;
    }
    /* a pair of backticks is code; everything stays text */
    function prose(tag, cls, text) {
      var e = el(tag, cls), parts = String(text).split(/`([^`\n]+)`/);
      parts.forEach(function (p, i) {
        if (i % 2) e.appendChild(el("code", "", p));
        else if (p) e.appendChild(doc.createTextNode(p));
      });
      return e;
    }
    /* SPEC-0789: `text` ends with the idea id `idea`, drawn as a link */
    function linked(tag, cls, text, idea) {
      if (!idea) return prose(tag, cls, text);
      var e = prose(tag, cls, text.slice(0, -String(idea).length));
      e.appendChild(names.ideaLink(doc, idea));
      return e;
    }
    function key(e, k) { e.nwKey = k; e.setAttribute("data-k", k); return e; }
    function button(k, cls, text, fn) {
      var b = key(el("button", cls, text), k);
      b.setAttribute("type", "button");
      b.addEventListener("click", function (ev) { fn(ev); });
      return b;
    }
    function fold(k) { return ui.id + "|" + k; }
    /* a tag or tile that swaps its short text for its long one */
    function swap(k, cls, short_, long_) {
      var b = button(k, cls, undefined, function () {
        ui.open[fold(k)] = !ui.open[fold(k)];
        b.classList.toggle("is-open", ui.open[fold(k)]);
        b.setAttribute("aria-expanded", ui.open[fold(k)] ? "true" : "false");
      });
      b.classList.toggle("is-open", !!ui.open[fold(k)]);
      b.setAttribute("aria-expanded", ui.open[fold(k)] ? "true" : "false");
      b.setAttribute("title", long_);
      return put(b, el("span", "it-short", short_), el("span", "it-long", long_));
    }
    function place(e, prop, share) { e.style[prop] = Math.round(Math.max(0, Math.min(1, share)) * 1e4) / 100 + "%"; }
    function bar(share, from, tone) {
      var track = el("span", "it-track"), fill = el("span", "it-fill" + (tone ? " is-" + tone : ""));
      place(fill, "width", share);
      if (from !== undefined) place(fill, "marginLeft", from);
      return put(track, fill);
    }
    function row(findingRow, why, plain) {
      var out = [ui.row(findingRow)];
      if (why) out.push(waiver(why.who, why.reason || "no reason recorded", plain));
      return out;
    }
    function waiver(who, reason, plain) {
      return put(el("div", "it-waive" + (plain ? " is-plain" : "")),
                 plain ? null : el("h3", "", "Waived" + (who ? " by the " + who : "")), prose("p", "", reason));
    }
    function diff(files) {
      return files.map(function (f) {
        var box = el("div", "it-diff"), head = el("div", "it-diff-head"), table = el("table"), body = el("tbody");
        put(head, el("span", "it-diff-name", f.name || "Change"), el("span", "it-added", "+" + f.added),
            el("span", "it-removed", "−" + f.removed));
        list(f.hunks).forEach(function (hunk, i) {
          var where = (hunk[0] || {}).context;            /* what followed the hunk header */
          if (i || where) {
            var gap = el("td", "it-gap", where ? "⋯ " + where : "⋯");
            gap.setAttribute("colspan", "3");
            put(body, put(el("tr"), gap));
          }
          hunk.forEach(function (l) {
            var cls = l.op === "+" ? "is-add" : l.op === "-" ? "is-del" : "";
            put(body, put(el("tr", cls), el("td", "it-no", l.op === "-" ? l.old : l.new),
                          el("td", "it-sign", l.op === "-" ? "−" : l.op === "+" ? "+" : ""),
                          el("td", "it-code", l.text)));
          });
        });
        return put(box, head, put(table, body));
      });
    }

    var make = {
      title: function (b) {
        var mark = el("span", "pane-sev is-" + b.sev);
        mark.setAttribute("aria-hidden", "true");
        return [put(el("div", "it-title"), mark, prose("h3", "", b.text))];
      },
      sub: function (b) {
        if (!b.status) return [el("p", "muted it-sub", b.text)];
        return [put(el("p", "muted it-sub"), el("span", "", b.text + ", "), el("b", "", b.status))];
      },
      note: function (b) { return [el("p", b.cls, b.text)]; },
      text: function (b) { return [el("div", "park-text it-own", b.text)]; },
      lead: function (b) { return [prose("p", "it-lead", b.text)]; },
      why: function (b) {
        var d = el("details", "it-why"), s = key(el("summary", "", "Why, in full"), "why");
        d.open = !!ui.open[fold("why")];
        d.addEventListener("toggle", function () { ui.open[fold("why")] = !!d.open; });
        return [put(d, s, prose("p", "it-prose", b.text))];
      },
      life: function (b) {
        var box = el("div", "it-life");
        b.steps.forEach(function (s) {
          var step = button("life:" + s.n, "it-step" + (s.cls ? " is-" + s.cls : ""), undefined,
                            function () { ui.pick(s.n, null); });
          put(box, put(step, el("span", "it-word", s.word), el("span", "muted", "round " + s.n)));
        });
        return [box];
      },
      waive: function (b) { return [waiver(b.who, b.text)]; },
      diff: function (b) { return diff(b.files); },
      fix: function (b) {
        var box = el("div", "it-fix" + (ui.open[fold("fix")] ? " is-open" : "")), clamped = false;
        put(box, el("h3", "", "Suggested fix"));
        b.blocks.forEach(function (x) {
          if (x.type === "diff") diff(list(x.files)).forEach(function (d) { box.appendChild(d); });
          else { clamped = true; box.appendChild(prose("p", "it-clamp", x.text)); }
        });
        if (clamped) {
          var all = button("showall", "it-all hidden", "Show all", function () {
            ui.open[fold("fix")] = true;
            box.classList.add("is-open");
            all.classList.add("hidden");
          });
          box.appendChild(all);
        }
        return [box];
      },
      done: function (b) {
        var mark = el("span", "it-check", b.checked ? "✓" : "☐");
        mark.setAttribute("aria-label", b.checked ? "done" : "not done");
        return [put(el("div", "it-done"), mark, put(el("div"), el("h3", "", "Done when"), prose("p", "", b.text)))];
      },
      files: function (b) {
        var box = el("div", "it-files");
        b.files.forEach(function (f) { box.appendChild(swap("file:" + f.path, "it-tag", f.base, f.path)); });
        return [box];
      },
      tiles: function (b) {
        var box = el("div", "it-tiles");
        b.tiles.forEach(function (t) {
          var e = put(el("div", "it-tile" + (t.tone ? " is-" + t.tone : "")), el("b", "", t.v), el("span", "muted", t.l));
          e.setAttribute("tabindex", "0");
          e.nwKey = "tile:" + t.l;
          box.appendChild(e);
        });
        return [box];
      },
      bars: function (b, at) {
        if (b.columns) {
          var cols = el("div", "it-cols");
          b.rows.forEach(function (r) {
            var col = button("rr:" + r.round, "it-col" + (r.cur ? " is-cur" : ""), undefined,
                             function () { ui.pick(r.round, r.target); });
            col.setAttribute("aria-pressed", r.cur ? "true" : "false");
            col.setAttribute("aria-label", r.name + ", score " + r.text);
            var box = el("span", "it-col-track"), fill = el("span", "it-col-fill" + (r.tone ? " is-" + r.tone : ""));
            place(fill, "height", r.value / 100);
            put(cols, put(col, el("b", r.tone === "fail" ? "it-fail" : "it-ok", r.text), put(box, fill),
                          el("span", "", r.round)));
          });
          return [cols];
        }
        var most = Math.max.apply(null, b.rows.map(function (r) { return r.value; }).concat([0]));
        var out = [];
        b.rows.forEach(function (r) {
          var cls = "it-bar" + (r.cur ? " is-cur" : "");
          var line = r.round === undefined ? el("div", cls) :
            button("rr:" + r.round, cls, undefined, function () { ui.pick(r.round, r.target); });
          if (r.round !== undefined) line.setAttribute("aria-pressed", r.cur ? "true" : "false");
          put(line, el("span", "it-name", r.name), b.flat ? el("span") : bar(most > 0 ? r.value / most : 0, undefined, r.tone),
              el("span", "it-value", r.text));
          out.push(line);
          if (r.error) {
            var error = key(el("pre", "it-error", r.error), "error:" + at + ":" + r.name + ":" + out.length);
            error.setAttribute("tabindex", "0");          /* it scrolls */
            out.push(error);
          }
        });
        return out;
      },
      agents: function (b) {
        return b.rows.map(function (r) {
          var at = r.text.indexOf(" $"), value = el("span", "it-value", at < 0 ? r.text : r.text.slice(0, at));
          if (at >= 0) put(value, el("span", "muted", r.text.slice(at)));
          return put(el("div", "it-bar is-agent" + (r.bad ? " is-bad" : "")), el("span", "it-name", r.name),
                     bar(r.width, r.start, r.bad ? "fail" : null), value);
        });
      },
      pics: function (b) {                       /* SPEC-0994: larger, with captions and roles */
        return [panels.strip(doc, { key: ui.id, files: b.pics, metadata: b.metadata }, true)];
      },
      findings: function (b) {
        var out = [];
        b.rows.forEach(function (r) { out = out.concat(row(r, b.reasons && b.reasons[r.key], b.plain)); });
        return out;
      },
      gauge: function (b) {
        var box = el("div", "it-gauge"), track = bar(b.score / 100, undefined, b.ok ? "ok" : "fail");
        var mark = el("span", "it-mark");
        place(mark, "left", b.pass / 100);
        put(track, mark);
        return [put(box, track, el("b", b.ok ? "it-ok" : "it-fail", String(b.score)),
                    el("span", "muted", "needs " + b.pass))];
      },
      acs: function (b) {
        var box = el("div", "it-acs");
        b.acs.forEach(function (a) {
          var short_ = a.icon + " " + a.n, label = "Criterion " + a.n + ", " + a.word;
          var look = "it-ac is-" + (a.word === "not" ? "partly" : a.word);   /* the mockup's one "not fully" look */
          var t = a.text ? swap("ac:" + a.n, look, short_, short_ + " " + a.text) :
            el("span", look, short_);
          if (!a.text) {                                     /* focusable all the same */
            t.setAttribute("tabindex", "0");
            t.nwKey = "ac:" + a.n;
          }
          t.setAttribute("title", label + (a.text ? ": " + a.text : ""));
          t.setAttribute("aria-label", label);
          box.appendChild(t);
        });
        return b.sum ? [box, el("p", "muted", b.sum)] : [box];
      },
      stack: function (b) {
        var box = el("div", "it-stack");
        b.parts.forEach(function (p) {
          var e = put(el("span", "it-part is-" + p.cls), el("b", "", p.n), el("span", "", " " + p.label));
          e.style.flexGrow = String(p.n);
          box.appendChild(e);
        });
        return [box];
      },
      steps: function (b) {
        var ol = el("ol", "it-steps");
        b.steps.forEach(function (s) {
          var text = put(el("div"), linked("span", "", s.text, s.idea), s.detail ? prose("div", "muted it-detail", s.detail) : null);
          var icon = el("span", "it-icon", s.icon);
          icon.setAttribute("aria-hidden", "true");
          put(ol, put(el("li", s.tone ? "is-" + s.tone : ""), icon, text));
        });
        return [ol];
      },
      outs: function (b) {
        return b.items.map(function (o) {
          return put(el("p", "it-out"), el("span", "", o.title),
                     o.sub ? linked("span", "muted", " · " + o.sub, o.idea) : null);
        });
      },
      commits: function (b) {
        return b.commits.map(function (x) {
          return put(el("p", "it-commit"), el("code", "", x.sha), el("span", "", " " + x.subject));
        });
      }
    };

    var head = el("div", "pane-head item-head");
    put(head, button("back", "tl-toggle pane-back", ui.backLabel || "← Findings", function () { ui.back(); }));
    if (m.heading) put(head, el("h2", "it-h", m.heading));
    if (m.nav) {
      var nav = el("span", "it-nav");
      var prev = button("nav-prev", "tl-toggle", "‹", function () { ui.go(m.nav.prev); });
      var next = button("nav-next", "tl-toggle", "›", function () { ui.go(m.nav.next); });
      prev.setAttribute("aria-label", "Previous finding");
      next.setAttribute("aria-label", "Next finding");
      put(head, put(nav, el("span", "muted", m.nav.index + " of " + m.nav.total), prev, next));
    }
    var body = el("div", "pane-scroll item-body");
    if (!m.blocks.length) body.appendChild(el("p", "muted", "not available"));
    m.blocks.forEach(function (b, i) {
      /* the fix, done-when and waiver blocks write their own heading */
      if (b.h) body.appendChild(el("h3", "it-block", b.h));
      make[b.t](b, i).forEach(function (e) { body.appendChild(e); });
    });
    return [head, body];
  }

  /* "Show all" only where the three lines cut something; needs the nodes in the page */
  function fit(node) {
    var kids = Array.prototype.filter.call(node.children || [], function (c) { return !!c.classList; });
    if (node.classList && node.classList.contains("it-fix") && !node.classList.contains("is-open")) {
      var clamps = kids.filter(function (c) { return c.classList.contains("it-clamp"); });
      /* the three lines are the first prose block's; later ones are hidden until Show all */
      var over = clamps.length > 1 || clamps.some(function (c) { return c.scrollHeight > c.clientHeight + 2; });
      kids.forEach(function (c) { if (c.classList.contains("it-all")) c.classList.toggle("hidden", !over); });
    }
    kids.forEach(fit);
  }

  var api = { itemModel: itemModel, wordsOf: wordsOf, renderItem: renderItem, fit: fit };
  if (web) window.nwItems = api;
  else module.exports = api;
})();
