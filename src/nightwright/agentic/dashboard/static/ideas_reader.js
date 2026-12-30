"use strict";
/* SPEC-0790: one idea in full, to the mockup in docs/design/ideas-page. The top holds the rules,
   pure: org text, the progress line, the action sentence, references and the detail rows.
   createReader asks GET /api/ideas/<id> and draws the reader. Idea text becomes text nodes only;
   the one thing built from it is the address of an http(s) link. ideas.js keeps the route, the
   list and the list's requests. */

(function () {
  var SPEC_STEP = { SPEC_WRITING: ["being written", false], SPEC_REVIEW: ["in review", false] };
  ["IMPLEMENTING", "GATING", "TRIAGING", "REVIEWING", "DIVERGENCE_TRIAGE", "CLOSING"].forEach(function (s) {
    SPEC_STEP[s] = ["accepted", true];
  });
  var PARTS = 8, FOLD_PX = 230, FOCUS_SCROLL_MS = 100;
  /* rules.INTERNAL_PROJECT: the only project whose bare SPEC-NNNN the list's `specs` holds */
  var OWN_PROJECT = "Meta-Tools";
  var TOKEN = /\[\[([^\[\]]+)\](?:\[([^\[\]]+)\])?\]|(https?:\/\/[^\s<>"'`\]]*[^\s<>"'`\].,;:!?*])|(?<=^|[\s(\[,;:\/])(?:~=?|=|`)(?![\s=])([^~`\n]{1,160}?)(?<![\s=])(?:=?~|=|`)(?=$|[\s).,;:!?'\]\/])|(?<=^|\s)\*(?!\s)([^*\n]{2,80})(?<!\s)\*(?=$|[\s.,:;])|(?<![A-Za-z0-9_-])([A-Z][A-Z0-9]*-\d+)(?![A-Za-z0-9_]|-\d)/gi;
  var ID = /(?<![A-Za-z0-9_-])([A-Z][A-Z0-9]*-\d+)(?![A-Za-z0-9_]|-\d)/g;
  var LIST = /^\s*(?:[-+]|(\d+)[.)])\s+(?:\[([ xX])\]\s+)?(.*)/;
  var FIND = /^- \[([ xX])\] \w+:\w+ (\w+) ([^:]+): (.*)$/;
  var STAMP = /\[(\d{4}-\d\d-\d\d)[^\]]*?(\d\d:\d\d)?\]/;

  /* ideas.js and this file use each other, so it is looked up when first needed */
  function base() { return typeof window !== "undefined" ? window.nwIdeas : require("./ideas.js"); }
  function drawer() { return typeof window !== "undefined" ? window.nwPictures : require("./pictures.js"); }
  function maps() { return typeof window !== "undefined" ? window.nwMapView : require("./map_view.js"); }
  function panels() { return typeof window !== "undefined" ? window.nwPanels : require("./runpanels.js"); }
  function own(map, key) { return map && Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined; }
  function missing(v) { return v === undefined || v === null || v === "" || v === "unknown" || v === "not recorded"; }
  /* an absent fact is said in words */
  function say(v) { return v === "none" ? "none" : missing(v) ? "not recorded" : String(v); }
  function set(v) { return v !== "none" && !missing(v); }
  function date(stamp, now) { return base().day(stamp, now) || say(stamp); }
  function hyphens(state) { return String(state).toLowerCase().replace(/_/g, "-"); }
  function linked(d) { return d.spec && typeof d.spec === "object" ? d.spec : null; }
  /* a foreign link's id may be another spec of this repo (SPEC-0780) */
  function unsure(s) { return !!s && (s.status === "foreign" || s.status === "?"); }
  function specId(d) { var s = linked(d); return s ? (set(s.via) ? s.via : s.id) : null; }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }

  /* ---- org text: a tree of blocks, then of inline parts ---- */

  function blocks(src) {
    var out = [], para = [], list = null, pre = null;
    function endPara() { if (para.length) out.push({ k: "p", text: para.join(" ") }); para = []; }
    function endList() { if (list) out.push(list); list = null; }
    String(src || "").split("\n").forEach(function (raw) {
      var l = raw.replace(/\s+$/, ""), m;
      if (/^\s*#\+begin_/i.test(l) && !pre) { endPara(); endList(); pre = []; return; }
      if (/^\s*#\+end_/i.test(l)) { if (pre) out.push({ k: "pre", text: pre.join("\n") }); pre = null; return; }
      if (pre) { pre.push(l); return; }
      if (!l.trim()) { endPara(); endList(); return; }
      if ((m = LIST.exec(l))) {
        endPara();
        var k = m[1] ? "ol" : "ul";
        if (!list || list.k !== k) { endList(); list = { k: k, items: [] }; }
        var box = m[2] === undefined ? "" : m[2] === " " ? "\u2610 " : "\u2611 ";
        list.items.push({ n: m[1] || null, text: box + m[3] });
        return;
      }
      if (list && /^\s+/.test(raw)) { list.items[list.items.length - 1].text += " " + l.trim(); return; }
      endList();
      if ((m = /^\*+\s+(.*)/.exec(l)) || (m = /^([A-Z][^.]{2,50}):$/.exec(l))) { endPara(); out.push({ k: "h3", text: m[1] }); return; }
      para.push(l.trim());
    });
    endPara();
    endList();
    if (pre) out.push({ k: "pre", text: pre.join("\n") });
    return out;
  }

  /* text that may name ids but is not formatted: [{t: "text"|"id", text}] */
  function mentions(text) {
    var x = String(text), out = [], from = 0, hit, find = new RegExp(ID.source, "g");
    while ((hit = find.exec(x))) {
      if (hit.index > from) out.push({ t: "text", text: x.slice(from, hit.index) });
      out.push({ t: "id", text: hit[1] });
      from = hit.index + hit[1].length;
    }
    if (x.length > from) out.push({ t: "text", text: x.slice(from) });
    return out;
  }

  /* a bare URL without the punctuation and the unpaired ")" that follow it */
  function bare(url) {
    while (/[.,;:!?*]$/.test(url) || (/\)$/.test(url) && url.split(")").length > url.split("(").length))
      url = url.slice(0, -1);
    return url;
  }

  /* [{t: "text"|"code"|"bold"|"link"|"id", ...}] */
  function inline(text) {
    var s = String(text), out = [], at = 0, m;
    var re = new RegExp(TOKEN.source, TOKEN.flags);
    function plain(x) { if (x) out.push({ t: "text", text: x }); }
    while ((m = re.exec(s))) {
      /* the flag is for the scheme's case only: an id is upper case */
      if (m[6] !== undefined && m[6] !== m[6].toUpperCase()) continue;
      plain(s.slice(at, m.index));
      at = m.index + m[0].length;
      if (m[1] !== undefined) {
        var target = m[1], label = m[2] === undefined ? target : m[2];
        if (/^https?:\/\//i.test(target)) out.push({ t: "link", href: target, text: label });
        else out = out.concat(mentions(label === target ? label : label + " (" + target + ")"));
      } else if (m[3] !== undefined) {
        var url = bare(m[3]);
        at = re.lastIndex = m.index + url.length;
        out.push({ t: "link", href: url, text: url });
      }
      else if (m[4] !== undefined) out.push({ t: "code", text: m[4] });
      else if (m[5] !== undefined) out.push({ t: "bold", parts: inline(m[5]) });
      else out.push({ t: "id", text: m[6] });
    }
    plain(s.slice(at));
    return out;
  }

  /* follow-up finding lines apart from the rest of the summary */
  function findings(src) {
    var rows = [], rest = [];
    String(src).split("\n").forEach(function (l) {
      var m = FIND.exec(l);
      if (!m) { rest.push(l); return; }
      var parts = m[4].split(" \u2014 ");
      rows.push({ line: l, done: m[1] !== " ", sev: m[2], who: m[3].split("/")[0].replace(/_/g, " "),
                  head: parts[0], body: parts.slice(1).join(" \u2014 ") });
    });
    return { rows: rows, rest: rest.join("\n") };
  }

  /* a Log entry: its day and time, and the text under it with any other headline words */
  function entry(text, now) {
    var lines = String(text).split("\n"), head = lines.shift(), m = STAMP.exec(head);
    if (!m) return { when: head, body: lines.join("\n") };
    var left = head.replace(m[0], "").replace(/^[*\s]+/, "").trim();
    if (left) lines.unshift(left);
    return { when: base().day(m[1], now) + (m[2] ? ", " + m[2] : ""), body: lines.join("\n") };
  }

  /* ---- what is known about other ideas and specs: `m` is ideas.js's model of the list ---- */

  function ownerOf(m, sid) {
    var found = m.items.filter(function (i) {
      var s = linked(i.row);
      return !!s && !unsure(s) && (s.id === sid || s.via === sid);
    });
    return found.length === 1 ? found[0] : null;     /* a spec two ideas claim leads to neither */
  }

  function reference(m, id) {
    if (/^IDEA-\d+$/.test(id)) { var item = m.find(id); return item ? { kind: "idea", id: item.id, item: item } : null; }
    var info = own(m.doc.specs, id);
    return info ? { kind: "spec", id: id, info: info, owner: ownerOf(m, id) } : null;
  }

  /* ---- the progress line: [name, words, "done"|"now"|""] ---- */

  function steps(d, specs, now) {
    var built = d.bucket === "built", no = built ? "skipped" : "not yet";
    var made = base().day(d.created, now) || "date unknown";
    if (d.bucket === "dropped")
      return [["Captured", made, "done"], ["Dropped", date(d.updated, now), "now"]];
    var log = Array.isArray(d.log) ? d.log.length : 0;
    var explored = d.explored > 0 || log > 0 || d.state === "INCUBATE";
    var run = base().liveRun(d), s = linked(d);
    var state = run ? run.state : null;
    if (state === "PARKED" || state === "WAITING") state = run.resume_to;
    var step = own(SPEC_STEP, state), spec, specDone = false;
    if (step) { spec = step[0]; specDone = step[1]; }
    else if (s) {
      spec = unsure(s) ? "status unknown" : say(s.status);
      specDone = !unsure(s) && s.status !== "missing" && set(s.status);
    } else if (/ unmerged$/.test(String(d.spec))) spec = "not merged yet";
    else spec = no;
    var info = s && !unsure(s) ? own(specs, specId(d)) : undefined;
    var epic = !!info && info.kind === "epic";
    var roll = d.rollup && typeof d.rollup === "object" ? d.rollup : null;
    var full = !!roll && roll.built === roll.total;
    var runs = Array.isArray(d.runs) ? d.runs.length : 0;
    var queue = epic
      ? ["Parts", roll ? roll.built + " of " + roll.total + " built" : "none yet", full]
      : ["Queue", runs ? (run ? hyphens(run.state) : plural(runs, "run")) : no, runs > 0 && !run];
    var all = [["Captured", made, true],
      ["Explored", explored ? (log ? plural(log, "log entry", "log entries") : "yes") : no, explored],
      ["Spec", spec, specDone], queue,
      ["Built", built ? (set(d.built_at) ? date(d.built_at, now) : "date not recorded") : "not yet", built]];
    var at = step && !step[1] ? 2 : epic && !built ? (full ? 4 : 3) : run ? 3 : s && !built ? 2 : -1;
    return all.map(function (x, k) { return [x[0], x[1], k === at ? "now" : x[2] ? "done" : ""]; });
  }

  /* "" when there is nothing to say */
  function sentence(d, specs) {
    if (d.bucket === "dropped" || base().liveRun(d)) return "";
    var s = linked(d), sid = specId(d);
    if (!s) return "";
    if (d.bucket === "built") return "Already built as " + sid + ".";
    var info = unsure(s) ? undefined : own(specs, sid);
    if (info && info.kind === "epic") return "This is an epic: its parts are queued, not the epic.";
    return "It has a spec. Queue " + sid + " from the roadmap.";
  }

  /* SPEC-0894: the line under the title, the first that applies; "" for none. `d.care` is absent
     from a saved build. */
  function careNote(d) {
    var care = d.care && typeof d.care === "object" ? d.care : {};
    if (care.closed) return care.closed.text;
    if (care.ask) {
      var a = care.ask;
      return ["nw asks: close this idea?",
              a["class"] !== "settled" && set(a.date) ? "Last check on " + a.date + ": " + a["class"] + "." : "",
              set(a.evidence) ? a.evidence : ""].filter(Boolean).join(" ");
    }
    return care.checked && (d.bucket === "open" || d.bucket === "in-flight")
      ? "Last check by nw on " + care.checked.date + ": " + care.checked["class"] + "." : "";
  }

  /* SPEC-0898: one line per proposal under the title */
  function proposalNotes(d) {
    var care = d.care && typeof d.care === "object" ? d.care : {};
    return (care.proposals || []).map(function (p) {
      var named = p.value + " (" + p.title + "). ";
      return (p.kind === "project" ? "nw proposes the project " + p.value + ". "
        : p.kind === "epic" ? "nw proposes the epic " + named
        : "nw proposes: this repeats " + named + "Accepting closes this idea. ") + p.why;
    });
  }

  /* [name, value]; `sections` says which of Epic, Parts and Waits for the side column has */
  function details(d, sections, now) {
    var s = linked(d), research = d.research, ext = d.extensions;
    function list(v) { return Array.isArray(v) ? (v.length ? v.join(", ") : "none") : say(v); }
    function yes(v) { return v === true ? "yes" : v === false ? "no" : say(v); }
    function object(v) {
      return v && typeof v === "object" ? Object.keys(v).map(function (k) { return k + " " + object(v[k]); }).join(", ") : say(v);
    }
    var explored = typeof d.explored !== "number" ? say(d.explored) : !d.explored ? "none"
      : d.explored + "\u00d7" + (set(d.explored_at) ? " (latest " + d.explored_at + ")" : "");
    var found = !research || typeof research !== "object" ? say(research)
      : set(research.root) ? research.root + " (" + say(research.source) + ")" : say(research.note);
    var lines = ext && typeof ext === "object" ? Object.keys(ext).map(function (k) {
      return (Array.isArray(ext) ? "" : k + ": ") + object(ext[k]);
    }) : [say(ext)];
    var rows = [["Kind", say(d.kind)], ["Priority", say(d.priority)], ["Tags", list(d.tags)],
      ["Bucket", say(d.bucket)], ["State", say(d.state)], ["Created", date(d.created, now)],
      ["Last change", date(d.updated, now)],
      ["Time logged", typeof d.clocked_hours !== "number" ? say(d.clocked_hours) : d.clocked_hours ? Number(d.clocked_hours.toFixed(2)) + " h" : "none"],
      ["Open clock", yes(d.clock_open)], ["Workstream", say(d.workstream)], ["Handed off", say(d.handed_off)],
      ["Explored", explored], ["Folded into", say(d.folded_into)], ["Superseded by", say(d.superseded_by)],
      ["Close reason", say(d.close_reason)], ["Research", found]];
    (d.postmerge_check || []).forEach(function (c) {
      rows.push(["Post-merge check", c.key + " " + c.state.replace(/_/g, " ") + (c.reason ? ": " + c.reason : "")]);
    });
    (lines.length ? lines : ["none"]).forEach(function (line) { rows.push(["Extensions", line]); });
    rows.push(["Spec status", !s ? "none" : s.status === "?" ? "not recorded" : say(s.status)],
      ["Spec title", s ? say(s.title) : "none"], ["Outbound", s ? yes(s.outbound) : "none"],
      ["Exported", s ? yes(s.exported) : "none"]);
    if (s && set(s.via)) rows.push(["Spec", s.id + ", superseded by " + s.via]);
    if (!sections.epic && !sections.parts)
      rows.unshift(["Epic", d.epic === "conflict" ? "conflicting" : say(d.epic)]);
    if (Array.isArray(d.runs) && !d.runs.length) rows.push(["Queue runs", "none"]);
    if (!sections.waits) rows.push(["Waits for", d.prerequisites === "none" ? "nothing" : say(d.prerequisites)]);
    return rows;
  }

  /* ---- the reader ----
     opts: doc, env (now, location, innerWidth, innerHeight, copy, select, visibility,
     setTimeout, clearTimeout), request, open() (is the view shown), repaint(). */

  function createReader(opts) {
    var doc = opts.doc, env = opts.env;
    var cur = null, cache = new Map(), card = null, focused = null;
    var keep = null, model = null, bodies = [], seen = null, address = null;
    var pictures = drawer().createPictures(doc), drawn = null;     /* SPEC-0796 */
    if (env.listen) env.listen("resize", function () { if (drawn) drawn.wire(); });

    function el(tag, cls, text) {
      var e = doc.createElement(tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(host) {
      for (var i = 1; i < arguments.length; i++) if (arguments[i]) host.appendChild(arguments[i]);
      return host;
    }
    function text(t) { return doc.createTextNode(String(t)); }
    /* a key that stays with the same control from one drawing to the next */
    function kept(node, name) {
      var n = seen.get(name) || 0;
      seen.set(name, n + 1);
      return keep(node, "read:" + name + ":" + n);
    }

    /* ---- hover card ---- */

    function hide() { if (card) card.classList.add("hidden"); }
    /* a focus scrolls its node into view: that scroll places the card again, any other hides it */
    function scrolled() {
      if (focused && doc.activeElement === focused.node) show(focused.ref, focused.node);
      else hide();
    }
    function tag(project) {
      var slot = own(model.slots, project);
      return el("span", "pj" + (slot ? " pj-s" + slot : ""), project);
    }
    function show(ref, node) {
      if (!card) return;
      var head, title, foot;
      if (ref.kind === "idea") {
        var i = ref.item, n = i.row.open_questions;
        head = add(el("span"), tag(i.project), text(" " + base().pair(i.row)));
        title = i.title;
        foot = i.pill[1] + (n ? ", " + plural(n, "open question") : "");
      } else {
        head = el("span", "", ref.id);
        title = say(ref.info.title);
        foot = "Spec, " + say(ref.info.status);
      }
      card.replaceChildren(head, el("b", "", title), el("span", "muted", foot));
      card.classList.remove("hidden");
      var r = node.getBoundingClientRect();
      var w = env.innerWidth ? env.innerWidth() : 0, h = env.innerHeight ? env.innerHeight() : 0;
      var cw = card.offsetWidth || 0, ch = card.offsetHeight || 0;
      var top = h && r.bottom + ch + 12 > h ? r.top - ch - 6 : r.bottom + 6;
      card.style.left = Math.max(8, w ? Math.min(r.left, w - cw - 12) : r.left) + "px";
      card.style.top = Math.max(8, top) + "px";
    }
    function hovers(node, ref) {
      var on = function () { show(ref, node); };
      node.addEventListener("mouseenter", on);
      node.addEventListener("focus", function () {
        var mine = focused = { ref: ref, node: node };
        env.setTimeout(function () { if (focused === mine) focused = null; }, FOCUS_SCROLL_MS);
        on();
      });
      node.addEventListener("mouseleave", hide);
      node.addEventListener("blur", hide);
      return node;
    }

    function refNode(id) {
      var ref = reference(model, id);
      if (!ref) return text(id);
      var to = ref.kind === "idea" ? ref.id : ref.owner && ref.owner.id;
      var a = el(to ? "a" : "span", "ref", id);
      if (to) a.href = "#/ideas/" + to;
      else a.setAttribute("tabindex", "0");
      return kept(hovers(a, ref), "ref:" + id);
    }

    /* ---- org text ---- */

    function parts(host, list) {
      list.forEach(function (p) {
        if (p.t === "text") add(host, text(p.text));
        else if (p.t === "code") add(host, el("code", "", p.text));
        else if (p.t === "bold") { var b = el("b"); parts(b, p.parts); add(host, b); }
        else if (p.t === "id") add(host, refNode(p.text));
        else {
          var a = el("a", "out", p.text);
          a.href = p.href;                              /* http(s) only */
          a.setAttribute("target", "_blank");
          a.setAttribute("rel", "noopener noreferrer");
          add(host, kept(a, "out:" + p.href));
        }
      });
      return host;
    }
    function line(tagName, value, cls) { return parts(el(tagName, cls), inline(value)); }
    function org(src) {
      return blocks(src).map(function (b) {
        if (b.k === "pre") return el("pre", "", b.text);
        if (b.k === "p" || b.k === "h3") return line(b.k, b.text);
        var list = el(b.k);
        b.items.forEach(function (i) {
          var li = line("li", i.text);
          if (i.n) li.setAttribute("value", i.n);
          add(list, li);
        });
        return list;
      });
    }
    function prose(src, cls) {
      var box = el("div", "prose" + (cls ? " " + cls : ""));
      org(src).forEach(function (n) { add(box, n); });
      return box;
    }

    /* ---- the detail request ---- */

    function stop() {
      if (cur && cur.retry !== null) { env.clearTimeout(cur.retry); cur.retry = null; }
    }

    async function ask() {
      var mine = cur;
      if (!mine || !mine.ask || !opts.open() || env.visibility() === "hidden") {
        if (mine && mine.ask) mine.failed = true;       /* asked when the list next answers */
        return;
      }
      stop();
      if (mine.busy) { mine.again = true; return; }
      mine.busy = true;
      mine.again = false;
      mine.failed = false;
      var had = cache.get(mine.id), res, body = null, changed = false;
      try {
        var r = await opts.request("/api/ideas/" + encodeURIComponent(mine.id), had && had.tag ? { "If-None-Match": had.tag } : {});
        res = r.res; body = r.val;
      } catch (e) { res = { status: 0 }; }
      if (mine !== cur) return;                         /* another idea is open, or none */
      mine.busy = false;
      if (res.status === 200 && body && body.id) {
        cache.set(mine.id, { doc: body, tag: res.headers ? res.headers.get("ETag") : null });
        changed = true;
        mine.error = "";
        mine.gone = false;
      } else if (res.status === 304 && had) {
        changed = !!mine.error || mine.gone;
        mine.error = "";
        mine.gone = false;
      } else if (res.status === 404) {
        changed = !mine.gone;
        mine.gone = true;
        cache.delete(mine.id);
      } else {
        var after = res.status === 503 && res.headers ? Number(res.headers.get("Retry-After")) : 0;
        if (after > 0) {
          mine.retry = env.setTimeout(function () {
            mine.retry = null;
            if (mine === cur) ask();
          }, after * 1000);
        } else mine.failed = true;
        var said = body && body.loading ? ""
          : "Can't load this idea: " + (body && body.error ? body.error : res.status || "no answer");
        changed = said !== mine.error;
        mine.error = said;
      }
      if (changed) opts.repaint();
      if (mine === cur && mine.again) ask();
    }

    /* the open idea: its id in the list, or the text of the address when the list has none;
       null when no idea is open */
    function select(id) {
      if (cur && cur.id === id) return;
      stop();
      hide();
      if (id === null) { cur = null; return; }
      var idea = /^IDEA-\d+$/.test(id);
      cur = { id: id, ask: idea, gone: !idea, busy: false, again: false, failed: false, retry: null,
              error: "", folds: new Set(), copied: "" };
      ask();
    }

    /* the list answered; `fresh` when its rev is new */
    function listed(fresh) {
      if (cur && (fresh || cur.failed)) ask();
    }

    /* the page was hidden: a retry that waits is left to the list's next answer */
    function pause() {
      if (cur && cur.retry !== null) { stop(); cur.failed = true; }
      hide();
    }

    function close() { stop(); hide(); cur = null; }

    /* ---- drawing ---- */

    function heading(name, count) {
      return add(el("h2", "", name), count ? el("span", "", count) : null);
    }

    function copy() {
      var mine = cur, href = String(env.location.href || env.location.hash);
      function done(how) {
        if (mine !== cur) return;
        mine.copied = how;
        mine.pick = how === "manual";
        opts.repaint();
      }
      var said;
      try { said = env.copy ? env.copy(href) : false; }
      catch (e) { said = false; }
      if (said === false) { done("manual"); return; }
      Promise.resolve(said).then(function () { done("done"); }, function () { done("manual"); });
    }

    function actions(d) {
      /* what nw closed is said under the title instead */
      var why = d.care && d.care.closed ? "" : sentence(d, model.doc.specs);
      var out = { why: why ? line("span", why, "why") : null, copy: [] };
      var b = el("button", "plain", cur.copied === "done" ? "Copied" : "Copy link");
      b.setAttribute("type", "button");
      b.addEventListener("click", copy);
      out.copy.push(keep(b, "copy"));
      if (cur.copied === "manual") {
        var field = el("input", "address");
        field.setAttribute("type", "text");
        field.setAttribute("readonly", "");
        field.setAttribute("aria-label", "Address of this idea");
        field.value = String(env.location.href || env.location.hash);
        field.addEventListener("focus", function () { if (field.select) field.select(); });
        address = field;
        out.copy.push(keep(field, "address"));
      }
      return out;
    }

    function summary(d, followup) {
      var box = el("div", "prose");
      if (!set(d.summary)) {
        add(box, el("p", "muted", "Nobody has written a summary. The title is all there is."));
      } else {
        var found = followup ? findings(d.summary) : { rows: [], rest: d.summary };
        found.rows.forEach(function (r) {
          var key = "find:" + r.line, row = el("details", "find-row");
          var sum = add(el("summary"), el("span", "sev " + r.sev, r.sev.replace(/_/g, " ")), line("span", r.head));
          var more = add(line("div", r.body), el("br"), text((r.done ? "Done. " : "") + "Found by " + r.who));
          if (cur.folds.has(key)) row.open = true;
          var folds = cur.folds;
          row.addEventListener("toggle", function () { if (row.open) folds.add(key); else folds.delete(key); });
          add(box, add(row, kept(sum, key), more));
        });
        org(found.rest).forEach(function (n) { add(box, n); });
      }
      return add(el("section"), heading(followup ? "Findings" : "Summary"), box);
    }

    /* SPEC-1000: the fold lines of the decisions and findings stored for the idea and its spec */
    function stored(d) {
      var found = d.attachments;
      if (!found) return [];
      if (found.error) return [el("p", "muted", "Stored pictures and decisions: not available")];
      return [["decisions", "Decisions"], ["findings", "Findings with pictures or metadata"],
              ["attached", "Attached pictures"]].filter(function (g) {     /* SPEC-1002 */
        return (found[g[0]] || []).length;
      }).map(function (g) {
        var key = "stored:" + g[0], row = el("details", "find-row stored"), more = el("div"), folds = cur.folds;
        var sum = kept(el("summary", "", g[1] + ", " + found[g[0]].length), key);
        found[g[0]].forEach(function (x) {
          var why = g[0] === "decisions" ? x.reason
            : g[0] === "attached" ? x.source : String(x.severity || "").replace(/_/g, " ");
          var pics = panels().strip(doc, x, true);
          Array.from(pics.children).forEach(function (f) {
            if (f.classList.contains("pane-figure")) kept(f.children[0], "pic:" + f.children[0].href);
          });
          add(more, add(el("div", "stored-entry"), x.title ? el("p", "stored-title", x.title) : null,
                        why ? el("p", "", why) : null, pics));
        });
        if (folds.has(key)) row.open = true;
        row.addEventListener("toggle", function () { if (row.open) folds.add(key); else folds.delete(key); });
        return add(row, sum, more);
      });
    }

    function questions(d) {
      var open = Array.isArray(d.open_questions) ? d.open_questions : [];
      var done = Array.isArray(d.resolved_questions) ? d.resolved_questions : [];
      var any = open.length + done.length;
      var box = add(el("section"), heading("Questions", any ? open.length + " open, " + done.length + " answered" : "none"));
      if (!any) return box;
      var ul = el("ul", "qs");
      [[open, ""], [done, "ok"]].forEach(function (g) {
        g[0].forEach(function (q) {
          var body = add(el("div"), set(q.priority) ? el("span", "pr", "Priority " + q.priority + " ") : null,
                         line("span", q.text), q.rationale ? prose(q.rationale, "muted") : null);
          add(ul, add(el("li", g[1]), body));
        });
      });
      return add(box, ul);
    }

    function log(d) {
      var all = Array.isArray(d.log) ? d.log.slice().reverse() : [];   /* the file's last is newest */
      var box = add(el("section"), heading("Log", all.length ? plural(all.length, "entry", "entries") + ", newest first" : "empty"));
      if (!all.length) return box;
      var ol = el("ol", "log"), folds = cur.folds, now = env.now();
      all.forEach(function (raw) {
        var e = entry(raw, now), body = prose(e.body, "body");
        var li = add(el("li"), el("time", "", e.when), body);
        bodies.push({ li: li, body: body, key: "log:" + raw, folds: folds });
        add(ol, li);
      });
      return add(box, ol);
    }

    /* once the nodes are on the page: draw the arrows and fold the long Log entries */
    function after() {
      if (drawn) drawn.wire();
      bodies.forEach(function (x) {
        if (!(x.body.scrollHeight > FOLD_PX)) return;
        var b = el("button", "more");
        b.setAttribute("type", "button");
        function fold() {
          var shut = !x.folds.has(x.key);
          x.body.classList.toggle("clip", shut);
          b.textContent = shut ? "Show all of it" : "Show less";
          b.setAttribute("aria-expanded", String(!shut));
        }
        b.addEventListener("click", function () {
          if (x.folds.has(x.key)) x.folds.delete(x.key); else x.folds.add(x.key);
          fold();
        });
        fold();
        add(x.li, kept(b, "fold:" + x.key));
      });
      bodies = [];
    }

    /* after the focus is restored: a new address field is selected */
    function settle() {
      if (!cur || !cur.pick || !address) return;
      cur.pick = false;
      address.focus();
      if (address.select) address.select();
    }

    function path(d) {
      var ul = el("ul", "path");
      steps(d, model.doc.specs, env.now()).forEach(function (s) {
        var li = add(el("li", s[2]), el("b", "", s[0]), text(s[1]));
        if (s[2] === "now") li.setAttribute("aria-current", "step");
        add(ul, li);
      });
      return ul;
    }

    /* an entry of the side column */
    function entryLink(ref, id) {
      if (!ref) return add(el("li"), text(id + " "), el("span", "st", "not found"));
      var to = ref.kind === "idea" ? ref.id : ref.owner && ref.owner.id;
      var a = el(to ? "a" : "span", "link");
      if (to) a.href = "#/ideas/" + to;
      else a.setAttribute("tabindex", "0");
      var name = ref.kind === "idea" ? ref.item.title : say(ref.info.title);
      var about = ref.kind === "idea" ? base().pair(ref.item.row) + ", " + ref.item.pill[1].toLowerCase()
        : ref.id + ", " + say(ref.info.status);
      add(a, el("span", "n", name), el("span", "st", about));
      return add(el("li"), kept(hovers(a, ref), "side:" + ref.id));
    }

    /* a campaign id, or another project's bare SPEC-NNNN, names nothing in the list */
    function waitEntry(w) {
      if (w.hidden) {                       /* SPEC-0861: an idea that is not listed still opens */
        var page = el("a", "ref", w.ref);
        page.href = "#/ideas/" + w.ref;
        return add(el("li"), kept(page, "side:" + w.ref), text(" "), el("span", "st", "idea, not listed"));
      }
      var run = w.ref_kind === "campaign";
      if (!run && !(w.ref_kind === "spec" && /^SPEC-/.test(w.ref) && w.project !== OWN_PROJECT)) {
        var ref = reference(model, w.ref), owner = ref ? null : ownerOf(model, w.ref);   /* a `via` */
        return entryLink(owner ? reference(model, owner.id) : ref, w.ref);
      }
      if (missing(w.project)) return entryLink(null, w.ref);
      return add(el("li"), text(w.ref + " "), el("span", "st", (run ? "queue run, " : "spec, ") + w.project));
    }

    function bar(roll) {
      var fill = el("i");
      fill.style.width = (roll.total ? 100 * roll.built / roll.total : 0) + "%";
      return add(el("div", "roll"), fill);
    }

    function side(d) {
      var out = el("aside", "side"), has = {}, now = env.now();
      function section(name) {
        var s = add(el("section"), el("h3", "", name));
        add(out, s);
        return s;
      }
      function entries(name, list) {
        if (!list.length) return false;
        add(section(name), add.apply(null, [el("ul")].concat(list)));
        return true;
      }
      var sec = null, all = null;
      if (set(d.epic) && d.epic !== "conflict") {
        has.epic = true;
        var owner = ownerOf(model, d.epic);
        var epic = sec = section("Epic");
        add(epic, add(el("ul"), entryLink(owner ? reference(model, owner.id) : reference(model, d.epic), d.epic)));
        var up = owner && owner.row.rollup;
        if (up && typeof up === "object") add(epic, bar(up), el("span", "st", up.built + " of " + up.total + " built"));
      }
      var roll = d.rollup && typeof d.rollup === "object" ? d.rollup : null;
      if (roll) {
        has.parts = true;
        var mine = unsure(linked(d)) ? null : specId(d);
        var kids = model.items.filter(function (i) {
          return mine && i.row.epic === mine && i.id !== d.id && !unsure(linked(i.row));
        });
        var bare = kids.filter(function (i) {
          return i.place === "open" && !linked(i.row) && !/ unmerged$/.test(String(i.row.spec));
        }).length;
        all = section("Parts");
        add(all, bar(roll), el("span", "st", roll.built + " of " + roll.total + " specs built" +
          (bare ? ", and " + plural(bare, "idea") + " with no spec yet" : "")));
        add(all, add.apply(null, [el("ul")].concat(kids.slice(0, PARTS).map(function (k) {
          return entryLink(reference(model, k.id), k.id);
        }))));
        if (kids.length > PARTS) add(all, el("span", "st", "and " + (kids.length - PARTS) + " more"));
      }
      /* SPEC-0789: the epic on the roadmap; an epic idea's own, beside its parts */
      var road = base().epicEntry(model, d);
      if (road.project) {
        var to = el("a", "ref", road.text);
        to.href = "#/roadmap/" + encodeURIComponent(road.project) + "/" + encodeURIComponent(road.text);
        var home = road.text === specId(d) && all ? all : sec || section("Epic");
        if (home !== all) has.epic = true;
        add(home, add(el("p"), el("span", "st", "On the roadmap: "), kept(to, "epic")));
      }
      var waits = Array.isArray(d.prerequisites) ? d.prerequisites : [];
      has.waits = entries("Waits for", waits.map(waitEntry));
      var held = Array.isArray(d.waited_on_by) ? d.waited_on_by : [];
      entries("Holds back", held.map(function (w) { return entryLink(reference(model, w.id), w.id); }));
      var runs = Array.isArray(d.runs) ? d.runs : [];
      entries(runs.length > 1 ? "Queue runs" : "Queue run", runs.map(function (r) {
        var day = base().day(r.day, now), a = el("a", "ref", day || r.id);
        a.href = "#/c/" + encodeURIComponent(r.id);
        return add(el("li"), kept(a, "run:" + r.id), text(" "),
                   el("span", "st", day ? hyphens(r.state) + ", " + r.id : date(r.day, now) + ", " + hyphens(r.state)));
      }));
      var closed = [];
      if (set(d.close_reason)) closed.push(prose(d.close_reason));
      if (set(d.folded_into)) closed.push(line("p", "Folded into " + d.folded_into));
      if (set(d.superseded_by)) closed.push(line("p", "Superseded by " + d.superseded_by));
      if (closed.length) add.apply(null, [section("Closed")].concat(closed));
      if (set(d.next) && d.bucket !== "built" && d.bucket !== "dropped")
        add(section("Suggested next step"), add(el("p"), el("code", "", d.next)));
      var ul = el("ul");
      details(d, has, now).forEach(function (r) {
        /* a fact is shown as it is; only the close reason is org text */
        var value = r[0] === "Close reason" ? line("span", r[1]) : parts(el("span"), mentions(r[1]));
        add(ul, add(el("li"), el("span", "st", r[0]), text(" "), value));
      });
      add(section("Details"), ul);
      return out;
    }

    /* what is under the back bar, around the row of actions: `item` the list's row, `m` the list's model, `names` the
       header's first line, `keeper` what keeps the focus */
    /* SPEC-0800: "See it on the map" of a design change drawn on the system map or a part of it */
    function onMap(picture, project, map) {
      var at = picture.inside;
      if (!map || picture.type !== "design change" || (at !== "system" && map.parts.indexOf(at) < 0)) return null;
      var a = el("a", "see");
      a.href = at === "system" ? maps().href(project) : maps().href(project, at, true);
      a.textContent = "See it on the map";
      return kept(a, "see");
    }

    /* SPEC-0800: the part line; a link when the project's map has that part */
    function partLine(part, project, map) {
      if (!map || map.parts.indexOf(part) < 0) return el("p", "where", "Part of " + part);
      var a = el("a", "ref");
      a.href = maps().href(project, part);
      a.textContent = part;
      return add(el("p", "where"), text("Part of "), kept(a, "part"));
    }

    function nodes(item, m, names, keeper) {
      model = m;
      keep = keeper;
      seen = new Map();
      bodies = [];
      address = null;
      drawn = null;
      var had = cur && cache.get(cur.id), d = had && had.doc;
      var out = { gone: !cur || cur.gone, before: [], why: null, copy: [], after: [] };
      if (out.gone || (!item && !d)) {
        out.before.push(el("p", "muted", out.gone ? (cur ? cur.id : "") + " was not found" : cur.error || "loading"));
        return out;
      }
      if (item) out.before.push(names, el("h1", "", item.title));
      if (cur.error) out.before.push(el("p", "problem", cur.error));
      if (!d) {
        if (!cur.error) out.after.push(el("p", "muted", "loading"));
        return out;
      }
      /* the header and the state follow the list, which may be newer than the detail */
      var now = Object.assign({}, d, item ? item.row : {}, {
        open_questions: d.open_questions, spec: item && linked(item.row) && linked(d)
          ? Object.assign({}, d.spec, item.row.spec) : item ? item.row.spec : d.spec });
      var followup = item ? item.followup : false;
      var pic = d.picture;
      var project = item ? item.project : d.project, map = own(model.doc.maps, project);
      drawn = pic ? pictures.section(pic, pic.stage, cur.folds, function (s) { return kept(s, "second"); },
                                     function (p) { return onMap(p, project, map); }) : null;
      var main = add.apply(null, [el("div", "text"), drawn && drawn.node, summary(d, followup)].concat(stored(d)));
      var talk = add(el("div", "talk"), questions(d), log(d));
      var acts = actions(now), note = careNote(now);
      var under = note ? [line("p", note, "care")] : [];
      /* another's words: only ids are read in them */
      proposalNotes(now).forEach(function (t) { under.push(parts(el("p", "care"), mentions(t))); });
      out.before.splice.apply(out.before, [item ? 2 : 0, 0].concat(under));
      if (pic) out.before.push(partLine(pic.part, project, map));
      out.before.push(path(now));
      out.why = acts.why;
      out.copy = acts.copy;
      out.after.push(add(el("div", "cols"), main, talk, side(now)));
      return out;
    }

    function cardNode() {
      card = el("div", "pop hidden");
      card.setAttribute("role", "tooltip");
      return card;
    }

    return { scrolled: scrolled, select: select, listed: listed, pause: pause, close: close, nodes: nodes, after: after, settle: settle,
             hide: hide, card: cardNode };
  }

  var api = { createReader: createReader, blocks: blocks, inline: inline, findings: findings, entry: entry,
              steps: steps, sentence: sentence, careNote: careNote, details: details, reference: reference, say: say };
  if (typeof window !== "undefined") window.nwIdeaReader = api;
  else module.exports = api;
})();
