/* SPEC-0648: the campaign page's identity line, rounds and dataflow drawing. `runModel` turns the
   campaign document into plain data (no DOM); `drawFlow` draws it as SVG with the document it is
   given. Elements come from createElementNS, text goes in through textContent, styling is by class
   and SVG presentation attributes (the CSP allows no style attribute). */
(function () {
  "use strict";

  var N = typeof module !== "undefined" && module.exports ? require("./worknames.js") : window.nwNames;
  var SVG_NS = "http://www.w3.org/2000/svg";

  var BUILD = ["implement", "gate", "review", "close"];
  var REVIEW_NODES = ["reviewers", "collator", "review_triage"];
  var HIGH = ["must_fix", "major", "blocker", "critical"];
  var STAGES = [["spec", "Spec"], ["implement", "Implement"], ["gate", "Gates"], ["review", "Review"],
                ["close", "Closing"]];
  var APART = [["waiting", "Waiting"], ["queue", "Queued"], ["parked", "Parked"]];
  /* current leaf -> box */
  var LEAF_BOX = { spec_write: "spec", spec_review: "spec_review", implement: "implement",
                   gate_run: "gates", gate_triage: "gate_triage", review_packet: "packet",
                   collator: "collator", review_triage: "review_triage", divergence: "divergence",
                   close: "close" };
  /* SPEC-0649: the steps drawn in every round, run or not, and what each one does */
  var STEPS = {
    spec_review: "Reviews the spec before it is accepted.",
    gate_triage: "Runs when a check fails, to find out why.",
    review_triage: "Decides which review findings to waive and which go back.",
    divergence: "Steps in when fix rounds keep raising new findings."
  };

  function isErr(v) {
    return v !== null && typeof v === "object" && !Array.isArray(v) &&
      Object.keys(v).length === 1 && typeof v.error === "string";
  }
  function good(v) { return !!v && typeof v === "object" && !isErr(v); }
  function num(v) { return typeof v === "number" && isFinite(v) ? v : null; }
  function list(v) { return Array.isArray(v) ? v : []; }
  function words(s) { return String(s).replace(/_/g, " "); }
  function capital(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  /* SPEC-0662: a reviewer as the campaign page names it; data keys keep the persona */
  var NAMES = { conformance_reviewer: "Conformance", test_reviewer: "Tests", adversarial_reviewer: "Adversarial" };
  function personaName(p) { return p ? NAMES[p] || capital(words(p)) : ""; }
  /* a run's verdict, or how it ended; "—" is a run row with no verdict */
  function said(run) {
    return run.verdict_status && run.verdict_status !== "—" ? run.verdict_status : run.status || "";
  }
  function count(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }
  function usd(v) { return "$" + (num(v) || 0).toFixed(2); }
  function at(ts) { var t = Date.parse(ts); return isNaN(t) ? null : t; }
  /* SPEC-0672: a duration as the campaign page says it, rounded as the mockup's `dur` */
  function dur(s) {
    if (num(s) === null) return "";
    if (s < 60) return Math.round(s) + "s";
    var m = Math.round(s / 60);
    if (s < 3600) return m + "m";
    return Math.floor(m / 60) + "h " + m % 60 + "m";
  }
  function seconds(visits) {
    return visits.reduce(function (sum, v) {
      var a = at(v.start), b = at(v.end);
      return sum + (a === null || b === null ? 0 : Math.max(0, (b - a) / 1000));
    }, 0);
  }

  /* SPEC-0794: how much of the total time `wall` was waiting, without parked time and never above
     it; null without the `waits` section or a total */
  function waitingOf(waits, wall) {
    if (!good(waits) || wall === null) return null;
    var total = Math.max(0, Math.min((num(waits.wait_s) || 0) - (num(waits.parked_s) || 0), wall));
    return { text: N.waitDur(total), causes: N.waitCauses(waits.causes, waits.limits, waits.limit_labels).map(function (c) {
      return [capital(c[0]), N.waitDur(Math.min(c[1], total))];
    }) };
  }

  function identity(doc) {
    var s = good(doc.state) ? doc.state : null;
    var flow = good(doc.flow) ? doc.flow : null;
    var facts = good(doc.facts) ? doc.facts : null;
    var medians = good(doc.flow_medians) ? doc.flow_medians : null;
    var visits = facts ? list(facts.visits) : [];
    var late = closingGates(visits);                       /* summed as the time chart draws them */
    visits = visits.map(function (v) { return late.indexOf(v) < 0 ? v : Object.assign({}, v, { phase: "close" }); });
    function rows(table) {
      return table.map(function (p) {
        var mine = visits.filter(function (v) { return v.phase === p[0]; });
        return { name: p[1], seconds: seconds(mine) };
      });
    }
    var cost = s ? num(s.cost_usd) || 0 : null, cap = s ? num(s.cap_usd) : null;
    if (cap !== null && cap <= 0) cap = null;
    var typical = medians && medians.cost ? num(medians.cost.median_usd) : null;
    var wall = flow && flow.time ? num(flow.time.wall_s) : null;
    var gaps = [];
    [doc.flow, doc.artifacts].forEach(function (part) {
      if (good(part)) list(part.gaps).forEach(function (g) { if (gaps.indexOf(g) < 0) gaps.push(g); });
    });
    var time = !facts ? [] : rows(STAGES).concat(rows(APART).filter(function (r) { return r.seconds > 0; }));
    var timeText = !facts ? "time per stage not available" :
      time.map(function (r) { return r.name + " " + dur(r.seconds); }).join(" · ");
    var costText = cost === null ? "cost not available" : usd(cost) + (cap === null ? " · no cap" : " of " + usd(cap));
    return {
      label: s ? s.label || doc.campaign : doc.campaign, title: s ? s.title || "" : "",
      identity: s && s.identity ? s.identity : null, specId: s ? s.spec_id || null : null,
      state: s ? capital(words(s.state).toLowerCase()) : "state not available",
      wall: wall === null ? "time not available" : dur(wall), waiting: waitingOf(doc.waits, wall),
      time: time, timeText: timeText, cost: costText,
      spent: cost === null ? "cost not available" : usd(cost), of: cap === null ? "no cap" : "of $" + cap,
      costDetail: costText + (typical === null ? "" : " · typical campaign " + usd(typical)),
      fill: cap === null || cost === null ? null : Math.min(cost / cap, 1),
      tick: cap === null || typical === null ? null : Math.min(typical / cap, 1),
      near: cap !== null && cost / cap >= 0.8,
      gaps: gaps,
      checks: list(doc.postmerge_check).map(function (c) {
        return "Post-merge check " + c.key + " " + words(c.state) + (c.reason ? ": " + c.reason : "");
      }),
      costTip: cost === null ? [] : [usd(cost) + (cap === null ? ", no cap" : " of the " + usd(cap) + " cap"),
                                     typical === null ? "" : "Typical campaign: " + usd(typical)]
    };
  }

  function runsById(doc) {
    var out = {};
    list(doc.runs).concat(list(doc.older_runs)).forEach(function (r) { out[r.run] = r; });
    return out;
  }

  function kind(severity) {
    return HIGH.indexOf(severity) >= 0 ? "hi" : severity === "nit" ? "nit" : "minor";
  }

  function isWaived(f) { return f.status === "waived" || !!f.waived_by; }

  function reviewOf(facts, n) {
    var mine = list(facts.rounds).filter(function (r) { return r.loop === n; });
    return mine.length ? mine[mine.length - 1] : null;
  }

  /* the artifacts entry whose reviewer runs are the review's: the loop numbers are not ours */
  function artifactsOf(doc, review) {
    if (!good(doc.artifacts)) return { entry: null, why: "not available" };
    var ids = review ? list(review.reviewers).map(function (r) { return r.run_id; }).filter(Boolean) : [];
    var hit = list(doc.artifacts.loops).filter(function (l) {
      return list(l.reviewers).some(function (r) { return ids.indexOf(r.run_id) >= 0; });
    });
    return { entry: hit.length ? hit[hit.length - 1] : null, why: "not recorded" };
  }

  function roundNumbers(facts) {
    var out = [];
    list(facts.visits).forEach(function (v) {
      if (BUILD.indexOf(v.phase) >= 0 && out.indexOf(v.round) < 0) out.push(v.round);
    });
    return out.sort(function (a, b) { return a - b; });
  }

  /* the gate events whose `ts` falls in one of these visits */
  function gatesIn(facts, visits) {
    return list(facts.gates).filter(function (g) {
      var t = at(g.ts);
      return t !== null && visits.some(function (v) { return t >= at(v.start) && t <= at(v.end); });
    });
  }

  function gateFailed(g) {
    var checks = list(g.checks);
    if (!checks.length) return g.ok === false;
    return checks.some(function (c) { return c.result === "fail" || c.result === "timeout"; });
  }

  function scored(review) {
    return num(review.score) === null || num(review.pass_score) === null ? null :
      "scored " + review.score + ", needs " + review.pass_score;
  }

  function sentBack(review, closed, gates, findings, n) {
    if (closed || (review && review.passed === true)) return { from: "close", text: "final checks failed" };
    if (!review) return { from: "gates", text: gates.some(gateFailed) ? "gates failed" : "sent back" };
    var back = findings.filter(function (f) {
      return REVIEW_NODES.indexOf(f.node) >= 0 && list(f.loops).indexOf(n) >= 0 && !isWaived(f);
    }).length;
    return { from: "review", open: back, text: "sent back with " + count(back, "open finding") + ", " +
      (scored(review) || "review asked for fixes") +
      (review.failed_on_score ? " · all reviewers passed" : "") };
  }

  /* a gate triage of the final checks is closing work, not another run of the gates; a visit in
     GATING is a real run of them again (a retry, or a resume after closing time's park) */
  function closingGates(visits) {
    var shut = false, found = [];
    visits.forEach(function (v) {
      if (v.phase === "close") shut = true;
      else if (v.phase === "implement" || v.phase === "review" || v.state === "GATING") shut = false;
      else if (shut && v.phase === "gate") found.push(v);
    });
    return found;
  }

  function box(id, node, title, lines, more) {
    var out = { id: id, node: node, title: title, lines: lines, off: false, bad: false, now: false,
                time: null, marks: [] };
    Object.keys(more || {}).forEach(function (k) { out[k] = more[k]; });
    return out;
  }

  function runModel(doc, picked) {
    var out = { ok: false, identity: identity(doc), rounds: [], round: null, newest: null,
                boxes: [], back: null, letThrough: null, regate: null, kept: 0 };
    if (!good(doc.facts) || !good(doc.flow)) return out;
    out.ok = true;
    var facts = doc.facts, flow = doc.flow, state = good(doc.state) ? doc.state.state : flow.state;
    var findings = list(flow.findings), runs = runsById(doc), nodeOf = flow.run_nodes || {};
    var numbers = roundNumbers(facts);
    var newest = numbers.length ? numbers[numbers.length - 1] : null;
    var n = numbers.indexOf(picked) >= 0 ? picked : newest;
    out.round = n;
    out.newest = newest;
    out.rounds = numbers.map(function (k) {
      var later = k !== newest, review = reviewOf(facts, k);
      var past = (review && review.passed === true) ||
        list(facts.visits).some(function (v) { return v.round === k && v.phase === "close"; }) ||
        (!later && (state === "MERGED" || state === "HANDED_OFF"));
      return { n: k, mark: later ? "↩" : past ? "✓" : "" };
    });

    var round = n === null ? 1 : n;
    var visits = list(facts.visits).filter(function (v) { return v.round === round; });
    var spec = list(facts.visits).filter(function (v) { return v.phase === "spec"; });
    function phase(p) { return visits.filter(function (v) { return v.phase === p; }); }
    function runsAt(vs, node) {
      var found = [];
      vs.forEach(function (v) {
        list(v.runs).forEach(function (id) { if (nodeOf[id] === node) found.push(runs[id] || { run: id }); });
      });
      return found;
    }
    function last(a) { return a.length ? a[a.length - 1] : null; }
    function notYet(id, node, title) { return box(id, node, title, ["not yet"], { off: true }); }

    var review = n === null ? null : reviewOf(facts, n);
    var art = artifactsOf(doc, review);
    out.entry = art.entry;
    out.why = art.why;
    var packet = art.entry ? art.entry.packet : null, coll = art.entry ? art.entry.collation : null;
    var anyPacket = packet || (good(doc.artifacts) ?
      list(doc.artifacts.loops).map(function (l) { return l.packet; }).filter(Boolean).pop() : null);
    /* a gate triage of the final checks is closing work, not another run of the gates */
    var triaging = closingGates(visits);
    var implement = phase("implement"), closing = phase("close");
    var gating = phase("gate").filter(function (v) { return triaging.indexOf(v) < 0; });
    var boxes = out.boxes;

    var drafts = runsAt(spec, "spec_write").length;
    boxes.push(box("spec", "spec_write", "Spec",
      [drafts ? count(drafts, "draft") : "given",
       anyPacket ? count(list(anyPacket.acs).length, "criterion", "criteria") : ""],
      { time: round === 1 && spec.length ? seconds(spec) : null, wall: seconds(spec) }));

    var impl = last(runsAt(implement, "implement"));
    if (implement.length) {
      var late = !!impl && impl.timed_out === true;
      boxes.push(box("implement", "implement", "Implement",
        [dur(seconds(implement)), late ? "timed out" : impl ? said(impl) : ""],
        { time: seconds(implement), bad: late }));
    } else boxes.push(notYet("implement", "implement", "Implement"));

    var gates = gatesIn(facts, gating);
    if (gating.length) {
      var gate = last(gates);
      boxes.push(box("gates", "gate_run", "Gates",
        [!gate ? "no result" : gate.ok ? "✓ passed" : "✗ failed", dur(seconds(gating))],
        { time: seconds(gating), bad: !!gate && gate.ok === false }));
    } else boxes.push(notYet("gates", "gate_run", "Gates"));

    var reached = n !== null && (!!review || phase("review").length > 0);
    if (!reached) boxes.push(notYet("packet", "review_packet", "Packet"));
    else if (packet && num(packet.covered) !== null) {
      boxes.push(box("packet", "review_packet", "Packet",
        [packet.covered + " of " + list(packet.acs).length, "criteria met"]));
    } else boxes.push(box("packet", "review_packet", "Packet", [art.why]));

    var reviewers = review ? list(review.reviewers) : [];
    reviewers.forEach(function (r) {
      var run = runs[r.run_id], running = !!run && run.status === "running";
      var marks = findings.filter(function (f) {
        return REVIEW_NODES.indexOf(f.node) >= 0 && list(f.loops).indexOf(n) >= 0 &&
          list(f.personas).indexOf(r.persona) >= 0;
      }).map(function (f) {
        return { key: f.key, kind: kind(f.severity), title: f.title,
                 label: f.title + ", " + words(f.severity || "unrated") + (f.status ? ", " + f.status : "") };
      });
      var passed = r.verdict === "pass";
      /* the artifacts count repeats too; `facts` counts only new findings */
      var theirs = list(art.entry && art.entry.reviewers).filter(function (a) { return a.persona === r.persona; })[0];
      var score = running ? "running" : r.verdict === null && r.score === null ? "no result" :
        (passed ? "✓" : "✗") + (num(r.score) === null ? "" : " " + r.score);
      boxes.push(box("rev:" + r.persona, "reviewers", personaName(r.persona), [score],
        { persona: r.persona, running: running, marks: marks, bad: !running && !!r.verdict && !passed,
          good: !running && passed,
          found: theirs && Number.isInteger(theirs.findings) ? theirs.findings : marks.length }));
    });
    if (!reviewers.length) boxes.push(box("rev:none", "reviewers", "Reviewers", ["not reached"], { off: true }));

    if (!reached) boxes.push(notYet("collator", "collator", "Collator"));
    else if (coll) {
      out.kept = num(coll.in_scope) || 0;
      var counts = [coll.merged + " merged"].concat(coll.out_of_scope ? [coll.out_of_scope + " out"] : []);
      var joined = counts.join(", ");                           /* the mockup's line, when it fits the box */
      boxes.push(box("collator", "collator", "Collator",
        [coll.raised + " in, " + coll.in_scope + " kept"].concat(joined.length <= 15 ? [joined] : counts)));
    } else boxes.push(box("collator", "collator", "Collator", [art.why]));

    if (closing.length) {
      var check = last(gatesIn(facts, closing));
      var title = state === "MERGED" ? "Merged" : "Closing";
      boxes.push(box("close", "close", title,
        [dur(seconds(closing.concat(triaging))), !check || (check.ok && state !== "MERGED") ? "final checks" : check.ok ? "final checks ok" : "checks failed"],
        { time: seconds(closing.concat(triaging)), bad: !!check && check.ok === false }));    /* as the mockup sums it */
    } else {
      boxes.push(notYet("close", "close", state === "MERGED" ? "Merged" : "Closing"));
    }

    var unfinished = !flow.finished && ["MERGED", "HANDED_OFF", "ABANDONED"].indexOf(state) < 0;
    var ahead = unfinished && n === newest;          /* both null before the first round */
    /* `lines` is null when the step did not run; then it says the first word that applies */
    function step(id, title, lines, needless, coming, more) {
      var b = box(id, id, title, lines || [needless ? "not needed" : coming ? "not yet" : "not run here"], more);
      if (!lines) { b.off = true; b.about = STEPS[id]; }
      boxes.push(b);
    }
    var specRuns = runsAt(spec, "spec_review");     /* SPEC-0649: a campaign step, any round */
    var raised = findings.filter(function (f) { return f.node === "spec_review"; }).length;
    step("spec_review", "Spec review", specRuns.length ? [count(raised, "finding")] : null,
         false, unfinished && newest === null);
    var higher = numbers.indexOf(n) < numbers.length - 1;
    var gt = last(runsAt(visits, "gate_triage"));
    step("gate_triage", "Gate triage",
         gt ? [said(gt) === "fix" ? "asked for a fix" : words(said(gt) || "ran")] : null,
         reached || closing.length > 0, ahead);
    var waived = findings.filter(function (f) {
      return isWaived(f) && Math.max.apply(null, list(f.loops)) === n;
    }).length;
    var rt = runsAt(visits, "review_triage");
    var passedOn = !rt.length && reached && (n !== newest || closing.length > 0 || !unfinished);
    var took = rt.reduce(function (s, r) { return s + (num(r.duration_s) || 0); }, 0);
    var spentT = rt.reduce(function (s, r) { return s + (num(r.cost_usd) || 0); }, 0);
    step("review_triage", "Triage",
         rt.length ? [waived ? waived + " waived" : "no waivers", took ? dur(took) + ", " + usd(spentT) : ""] :
           passedOn ? ["no waivers", "all passed on"] : null,
         closing.length > 0, ahead, { name: "Review triage", idle: passedOn });
    var dg = last(runsAt(visits, "divergence"));
    step("divergence", "Divergence", dg ? [words(said(dg) || "ran")] : null,
         closing.length > 0 || n !== newest, ahead);

    /* gate triage after closing, told by the order of visits: a Definition-of-Done failure leaves
       no failed gate event. Earlier gate visits are looked past: a wait or a park splits a triage */
    var after = null, regated = 0;
    list(facts.visits).forEach(function (v) {
      if (v.round === n && after === "close" && runsAt([v], "gate_triage").length) { regated += 1; after = "gate"; }
      if (v.phase !== "gate" && BUILD.indexOf(v.phase) >= 0) after = v.phase;
    });
    if (regated) {
      out.regate = { text: "final checks failed " + (regated === 1 ? "once" : regated === 2 ? "twice" : regated + " times") +
                     (state === "MERGED" && n === newest ? ", then merged" : "") };
    }

    /* SPEC-0650: the runs behind each box, for the pane */
    var mine = { spec: runsAt(spec, "spec_write").concat(runsAt(spec, "spec_review")), spec_review: specRuns, implement: runsAt(implement, "implement"),
                 gates: runsAt(gating, "gate_run"), close: runsAt(closing, "close"),
                 packet: runsAt(visits, "review_packet"), collator: runsAt(visits, "collator"),
                 gate_triage: runsAt(visits, "gate_triage"), review_triage: runsAt(visits, "review_triage"),
                 divergence: runsAt(visits, "divergence") };
    boxes.forEach(function (b) {
      var id = b.persona && reviewers.filter(function (r) { return r.persona === b.persona; })[0].run_id;
      b.runs = b.persona ? (runs[id] ? [runs[id]] : []) : (mine[b.id] || []).filter(function (r, k, all) {
        return all.map(function (x) { return x.run; }).indexOf(r.run) === k;     /* two visits, one run */
      });
    });
    out.checks = gates;

    var closed = closing.length > 0;
    if (n !== null && higher) out.back = sentBack(review, closed, gates.concat(gatesIn(facts, closing)), findings, n);
    if (review && review.passed === false && closed) {
      out.letThrough = (scored(review) ? scored(review) + " · " : "") + "let through";
    }

    var live = unfinished && state !== "PARKED";
    if (n === null) {
      boxes.forEach(function (b) {
        if (b.id === "spec" || STEPS[b.id]) return;
        b.off = true;
        b.lines = [b.id === "rev:none" ? "not reached" : "not yet"];
      });
    }
    if (live && n === newest) {
      var leaf = flow.current_leaf;
      boxes.forEach(function (b) {
        b.now = leaf === "reviewers" ? !!b.running : !!leaf && LEAF_BOX[leaf] === b.id;
        if (b.now) b.off = false;
        if (b.now && b.about) b.lines = ["not yet"];  /* current, its run not recorded so far */
      });
    }
    if (n === null && live) boxes[0].now = true;
    return out;
  }

  /* ---- the drawing ---- */

  var COLUMN = { spec: 0, implement: 1, gates: 2, packet: 3, collator: 5, close: 7,
                 spec_review: 0, gate_triage: 2, review_triage: 6, divergence: 6 };
  var MARK_STEP = 21;

  function lineWidth(found) { return Math.max(1.5, Math.min(26, 3.2 * found)); }

  /* `opts`: width, height (the host's), narrow, selected (a box id), onBox(box), onMore(box),
     onMark(box, key), watch(node, key) */
  function drawFlow(doc, model, opts) {
    function el(tag, cls, attrs, text) {
      var e = doc.createElementNS(SVG_NS, tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
      if (text !== undefined) e.textContent = String(text);
      return e;
    }
    function control(g, key, label, fn, previewed) {
      g.nwKey = key;
      [["data-k", key], ["tabindex", "0"], ["role", "button"], ["aria-label", label]].forEach(function (a) {
        g.setAttribute(a[0], a[1]);
      });
      if (!previewed) g.appendChild(el("title", "", {}, label));
      g.addEventListener("click", function () { fn(); });
      g.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault();
        fn();
      });
    }
    var reviewers = [], most = 0, byId = {};
    model.boxes.forEach(function (b) {
      byId[b.id] = b;
      if (b.id.indexOf("rev:") === 0) reviewers.push(b);
      if (b.time !== null) most = Math.max(most, b.time);
    });
    /* SPEC-0672: the mockup's measures. SPEC-0662: never below a smallest height; a phone's is fixed */
    var extra = 48 * Math.max(0, reviewers.length - 3);
    var W = Math.max(1200, opts.width || 0);
    var H = opts.narrow ? 290 + extra : Math.max(250 + extra, opts.height || 0);
    var nw = Math.min(116, W * 0.08), rw = Math.min(222, W * 0.168);
    var gap = (W - 28 - nw * 7 - rw) / 7;
    var X = [], x = 14, i;
    for (i = 0; i < 8; i += 1) { X.push(x); x += (i === 4 ? rw : nw) + gap; }
    var top = 26, bottom = H - 46, mid = (top + bottom) / 2, nh = 92;
    var small = opts.narrow ? 44 : Math.max(39, Math.min(50, (H - 292) * 0.1 + 40));
    var low = mid + nh / 2 + 10;
    var svg = el("svg", "run-graph", { viewBox: "0 0 " + W + " " + H, width: W, height: H });
    svg.appendChild(el("rect", "run-frame", { x: X[3] - 12, y: 4, width: X[6] + nw - X[3] + 24, height: bottom, rx: 8 }));
    svg.appendChild(el("text", "run-title", { x: X[3], y: 20 }, "Review"));

    var free = bottom - top - 16, rows = reviewers.length;
    var rh = Math.min(66, (bottom - top - 32) / Math.max(3, rows));
    var space = rows > 1 ? Math.min((free - rows * rh) / (rows - 1), 40) : 0;
    var first = top + 8 + (free - rows * rh - space * (rows - 1)) / 2;

    function path(cls, d, width) {
      var p = el("path", cls, { d: d, "stroke-width": width });
      svg.appendChild(p);
      return p;
    }
    function curve(x1, y1, x2, y2, width, cls) {
      var m = (x1 + x2) / 2;
      return path(cls || "run-line", "M" + x1 + " " + y1 + "C" + m + " " + y1 + " " + m + " " + y2 + " " + x2 + " " + y2, width);
    }
    /* SPEC-0672: the mockup's `flow()`: blue along the main row, grey into Closing and to a step
       that did not run */
    var line = "run-line is-carried";
    function stemLine(id) { return "run-line" + (byId[id] && !byId[id].off && !byId[id].idle ? " is-carried" : ""); }
    curve(X[0] + nw, mid, X[1], mid, 1.5, line);
    curve(X[1] + nw, mid, X[2], mid, 1.5, line);
    curve(X[2] + nw, mid, X[3], mid, 1.5, line);
    reviewers.forEach(function (b, k) {
      var y = first + k * (rh + space) + rh / 2;
      curve(X[3] + nw, mid, X[4], y, 1.5, line);
      var into = mid + (k - (rows - 1) / 2) * 13;
      curve(X[4] + rw, y, X[5], into, b.found === undefined ? 1.5 : lineWidth(b.found), line + " run-found")
        .setAttribute("data-from", b.id);
    });
    curve(X[5] + nw, mid, X[6], mid, lineWidth(model.kept || 0), line + " run-kept");
    curve(X[6] + nw, mid, X[7], mid, 1.5, "run-line");
    function stem(column, y1, y2, cls) {
      var cx = X[column] + nw / 2;
      path(cls, "M" + cx + " " + y1 + "V" + y2, 1.5);
    }
    stem(0, mid + nh / 2, low, stemLine("spec_review"));
    stem(2, mid + nh / 2, low, stemLine("gate_triage"));
    var above = mid - nh / 2 - 10 - small;
    stem(6, above + small, mid - nh / 2, "run-line");

    function chip(cx, cy, text, cls) {
      var w = text.length * 6.6 + 12;
      cx = Math.max(w / 2 + 2, Math.min(W - w / 2 - 2, cx));
      svg.appendChild(el("rect", "run-chip", { x: cx - w / 2, y: cy - 10, width: w, height: 19, rx: 9 }));
      svg.appendChild(el("text", cls, { x: cx, y: cy + 4, "text-anchor": "middle" }, text));
    }
    if (model.back) {
      var by = model.back.from, to = X[1] + nw / 2, y = H - 20, from, head;
      var wide = model.back.open === undefined ? 3 : Math.max(2.5, Math.min(20, model.back.open * 2));
      if (by === "gates") {      /* out of the box's side and down the gap: Gate triage is below */
        var side = X[2] + nw, start = mid + 30;
        from = side + (gap - 12) / 2;
        head = "M" + side + " " + start + "H" + (from - 8) + "Q" + from + " " + start + " " + from + " " + (start + 8);
      } else {
        /* from Closing, the line below has the middle of the box */
        from = (by === "close" ? X[7] + (model.regate ? 24 : 0) : X[6]) + nw / 2;
        head = "M" + from + " " + (mid + nh / 2);
      }
      path("run-back", head + "V" + (y - 10) + "Q" + from + " " + y + " " + (from - 10) + " " + y +
           "H" + (to + 10) + "Q" + to + " " + y + " " + to + " " + (y - 10) + "V" + (mid + nh / 2 + 7), wide);
      svg.appendChild(el("path", "run-arrow", { d: "M" + (to - wide / 2 - 6) + " " + (mid + nh / 2 + 10) + "h" + (wide + 12) +
                                                  "l" + -(wide / 2 + 6) + " -10z" }));
      chip((from + to) / 2, y, "↩ " + model.back.text, "run-back-text");
    }
    if (model.regate) {          /* Closing to Gate triage */
      var out = X[7] + nw / 2, back = X[2] + nw / 2, lane = model.back ? H - 41 : H - 20, foot = low + small;
      path("run-regate", "M" + out + " " + (mid + nh / 2) + "V" + (lane - 10) + "Q" + out + " " + lane + " " + (out - 10) + " " + lane +
           "H" + (back + 10) + "Q" + back + " " + lane + " " + back + " " + (lane - 10) + "V" + (foot + 8), 3);
      svg.appendChild(el("path", "run-arrow", { d: "M" + (back - 7) + " " + (foot + 10) + "h14l-7 -8z" }));
      chip((out + back) / 2, lane, "↩ " + model.regate.text, "run-regate-text");
    }
    if (model.letThrough) {      /* clear of every box: above Closing, on a stem like Divergence's */
      var said = model.letThrough.split(" · "), high = said.length * 15 + 7, over = mid - nh / 2 - 10 - high;
      var cx = X[7] + nw / 2, half = Math.min(nw / 2 + 13, gap - 16 + nw / 2, 72);
      path("run-line run-leader", "M" + cx + " " + (over + high) + "V" + (mid - nh / 2), 1.5);
      svg.appendChild(el("rect", "run-chip", { x: cx - half, y: over, width: half * 2, height: high, rx: 9 }));
      said.forEach(function (t, k) {
        svg.appendChild(el("text", "run-through-text", { x: cx, y: over + 15 + k * 15, "text-anchor": "middle" }, t));
      });
    }

    function node(b, left, y, width, height) {
      var g = el("g", "run-node" + (b.off ? " is-off" : "") + (b.idle ? " is-idle" : "") + (b.bad ? " is-bad" : "") + (b.now ? " is-now" : "") +
                 (opts.selected === b.id ? " is-on" : ""), { "data-box": b.id });
      control(g, "box:" + b.id, (b.name || b.title) + ": " + b.lines.filter(Boolean).join(", ") +
              (b.now ? ", current" : ""), function () { opts.onBox(b); }, !!opts.watch);
      if (opts.watch) opts.watch(g, "box:" + b.id);
      g.appendChild(el("rect", "run-box", { x: left, y: y, width: width, height: height, rx: 7 }));
      svg.appendChild(g);
      return g;
    }
    function text(g, cls, x, y, value, anchor) {
      g.appendChild(el("text", cls, anchor ? { x: x, y: y, "text-anchor": anchor } : { x: x, y: y }, value));
    }
    model.boxes.forEach(function (b) {
      if (b.id.indexOf("rev:") === 0) return;
      var left = X[COLUMN[b.id]], sub = b.id === "spec_review" || b.id === "gate_triage" || b.id === "divergence";
      var y = b.id === "divergence" ? above : sub ? low : mid - nh / 2;
      var g = node(b, left, y, nw, sub ? small : nh);
      text(g, "run-title", left + 10, y + (sub ? 16 : 21), b.title);
      var said = b.lines[0] || "", passed = !sub && said.indexOf("✓ ") === 0;
      var row = el("text", sub ? "run-muted" : "run-text", { x: left + 10, y: y + (sub ? 31 : 42) }, passed ? undefined : said);
      if (passed) {              /* the tick is green, its word is not */
        row.appendChild(el("tspan", "run-tick", {}, "✓"));
        row.appendChild(el("tspan", "", {}, said.slice(1)));
      }
      g.appendChild(row);
      if (!sub && b.lines[1]) text(g, "run-muted", left + 10, y + 60, b.lines[1]);
      if (!sub && b.lines[2]) text(g, "run-muted", left + 10, y + 76, b.lines[2]);
      if (!sub && b.time !== null && most > 0) {
        g.appendChild(el("rect", "run-time-track", { x: left + 10, y: y + nh - 15, width: nw - 20, height: 6, rx: 1 }));
        g.appendChild(el("rect", "run-time", { x: left + 10, y: y + nh - 15, width: Math.max(2, (nw - 20) * b.time / most), height: 6, rx: 1 }));
      }
    });
    reviewers.forEach(function (b, k) {
      var y = first + k * (rh + space), left = X[4];
      var g = node(b, left, y, rw, rh);
      text(g, "run-title", left + 10, y + 20, b.title);
      text(g, "run-score" + (b.good ? " is-ok" : b.bad ? " is-fail" : ""), left + rw - 10, y + 20, b.lines[0], "end");
      if (b.persona && !b.marks.length) text(g, "run-muted", left + 10, y + rh - 13, "nothing raised");
      var slots = Math.max(1, Math.floor((rw - 18) / MARK_STEP));
      var shown = b.marks.length > slots ? slots - 1 : b.marks.length;
      var cy = y + rh - Math.min(17, rh * 0.27);
      b.marks.slice(0, shown).forEach(function (m, j) {
        /* on a phone marks are too close to be targets: the box under them opens the list */
        var cx = left + 18 + j * MARK_STEP, s = el("g", "run-mark is-" + m.kind + (opts.narrow ? " is-still" : ""), {});
        if (!opts.narrow) control(s, "mark:" + b.persona + ":" + m.key, m.label, function () { opts.onMark(b, m.key); }, true);
        s.setAttribute("data-mark", m.key);
        if (opts.watch && !opts.narrow) opts.watch(s, "f:" + m.key);
        s.appendChild(el("rect", "run-hit", { x: cx - 10, y: cy - 10, width: 20, height: 20, rx: 4 }));
        s.appendChild(m.kind === "hi" ? el("rect", "run-sev", { x: cx - 6, y: cy - 6, width: 12, height: 12, rx: 2 })
                                      : el("circle", "run-sev", { cx: cx, cy: cy, r: m.kind === "nit" ? 3 : 5 }));
        svg.appendChild(s);
      });
      if (shown < b.marks.length) {
        var more = el("g", "run-more" + (opts.narrow ? " is-still" : ""), {}), mx = left + 18 + shown * MARK_STEP;
        if (!opts.narrow) control(more, "more:" + b.persona, (b.marks.length - shown) + " more findings of " + b.title,
                                  function () { opts.onMore(b); });         /* opens, never toggles off */
        more.setAttribute("data-marks", b.marks.slice(shown).map(function (m) { return m.key; }).join(" "));
        more.appendChild(el("rect", "run-hit", { x: mx - 10, y: cy - 10, width: 20, height: 20, rx: 4 }));
        text(more, "run-muted", mx, cy + 4, "+" + (b.marks.length - shown), "middle");
        svg.appendChild(more);
      }
    });
    return svg;
  }

  var api = { runModel: runModel, drawFlow: drawFlow, reviewOf: reviewOf, artifactsOf: artifactsOf, lineWidth: lineWidth, good: good, kind: kind, words: words,
              isWaived: isWaived, dur: dur, personaName: personaName, runsById: runsById, roundNumbers: roundNumbers, closingGates: closingGates, STAGES: STAGES,
              BUILD: BUILD, REVIEW_NODES: REVIEW_NODES };
  if (typeof window !== "undefined") window.nwRun = api;
  else module.exports = api;
})();
