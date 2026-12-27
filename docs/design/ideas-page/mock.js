"use strict";
const D = JSON.parse(document.getElementById("data").textContent), I = D.ideas, BY = new Map(I.map(i => [i.id, i])), $ = id => document.getElementById(id);
const SLOT = {"Meta-Tools":1,"boardwright":2,"comfort-assistant":3,"RatosBar":4,"jerome":5,"pwrctl":6,"":7};
const BUCKET = [["open","Open"],["in-flight","In flight"],["built","Built"],["dropped","Dropped"]];
const NOW = new Date(D.at || "2026-12-26T23:00"), S = {p:null, b:"open", q:"", fu:false, id:null, n:80, plan:null, g:null};
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const pname = p => p || "(no project)", tag = p => `<span class="pj pj-s${SLOT[p]||8}">${esc(pname(p))}</span>`;
const FU = /^\w*fug?:(\S+) \[([^\]]+)\] review follow-ups \((\d+) findings?\)/;
I.forEach(i => { const m = FU.exec(i.t); if (m) { i.fu = m; i.title = `${m[3]} review ${m[3]==="1"?"finding":"findings"} left over from ${m[2]}`; } else i.title = i.t;
  i.after = (i.after||[]).filter(a => a !== "none"); });
const HOLDS = new Map(); I.forEach(i => i.after.forEach(a => HOLDS.set(a, [...(HOLDS.get(a)||[]), i])));
const day = s => s ? new Date(s).toLocaleDateString("en-US", {month:"short", day:"numeric", ...(s.slice(0,4)!=="2026"?{year:"numeric"}:{})}) : "";
const age = s => { if (!s) return ""; const h = (NOW - new Date(s))/36e5; return h < 1 ? "now" : h < 24 ? Math.floor(h)+"h" : h < 336 ? Math.floor(h/24)+"d" : Math.floor(h/168)+"w"; };
const pair = i => `${i.id} / ${i.s ? i.s.id : "no spec yet"}`;
const word = i => { const r = (i.q||[])[0]; if (i.b === "built") return "Built"; if (i.b === "dropped") return "Dropped";
  if (r && !/merged|abandoned|handed-off/.test(r.st)) return "In the queue, " + r.st.replace(/-/g," ");
  if (i.s) return i.s.kind === "epic" ? "Epic, " + (i.roll ? i.roll[0]+" of "+i.roll[1]+" built" : i.s.st) : "Spec " + (i.s.st === "missing" ? "being written" : i.s.st);
  return i.x || i.st === "INCUBATE" ? "Explored" : "Idea"; };
/* the pill: one short state, in one of eight looks; a filled pill is work going on or a person needed */
const RUN = {"spec-writing":"Writing the spec","spec-review":"Spec in review","spec":"Writing the spec",queued:"Waiting",implementing:"Building",gating:"Running tests",reviewing:"In review","closing":"Closing",merging:"Merging",preparing:"Starting"};
const GROUP = {run:"Running",wait:"Waiting",stop:"Stopped",ready:"Not in the queue",epic:"Epics",asked:"Explored",idea:"New"};
I.forEach(i => { const r = (i.q||[])[0], live = r && !/merged|abandoned|handed-off/.test(r.st); if (live && i.b === "open") i.b = "in-flight";
  i.pill = i.b === "built" ? ["built","Built"] : i.b === "dropped" ? ["drop","Dropped"]
    : live ? /park|escalat|held/.test(r.st) ? ["stop", "Stopped, " + (r.why || "needs a decision")] : r.st === "queued" || r.st === "waiting" ? ["wait", (r.on ||= i.after.find(a => BY.get(a) && !/built|dropped/.test(BY.get(a).b))) ? "Waiting for " + r.on : "Waiting for a slot"] : ["run", RUN[r.st] || r.st.replace(/-/g," ")]
    : i.s?.kind === "epic" ? ["epic", "Epic" + (i.roll ? `, ${i.roll[0]} of ${i.roll[1]} built` : "")]
    : i.s ? ["ready", i.s.st === "missing" ? "Spec missing" : i.s.st === "accepted" ? "Spec ready, not queued" : "Spec " + i.s.st.replace(/-/g," ") + ", not queued"]
    : i.b === "in-flight" ? ["ready","Started, not queued"] : i.x || i.st === "INCUBATE" ? ["asked","Explored"] : ["idea","New"]; });
const pill = i => `<span class="pill p-${i.pill[0]}">${esc(i.pill[1])}</span>`;
/* prose: escaped first, then formatted */
function inline(s) { return esc(s)
  .replace(/\[\[([^\]]+)\]\[([^\]]+)\]\]/g, "$2").replace(/\[\[([^\]]+)\]\]/g, "$1")
  .replace(/(^|[\s(\[,;:/])(?:~=?|=|`)([^~`\n]{1,160}?)(?:=?~|=|`)(?=$|[\s).,;:!?'\]/])/g, "$1<code>$2</code>")
  .replace(/(^|\s)\*([^*\n]{2,80})\*(?=$|[\s.,:;])/g, "$1<b>$2</b>")
  .replace(/\b(IDEA-\d+(?!-?\d)|(?:SPEC|BOARDWRIGHT|JEROME|COMFORTASS|RATOSBAR|PWRCTL)-\d{4})\b(?![^<]*<\/code>)/g, m => ref(m)); }
const known = id => BY.get(id) || (D.specs[id] && {spec:id, ...D.specs[id]});
const ref = id => known(id) ? `<a class="ref" data-ref="${id}" href="#/ideas/${BY.has(id) ? id : (I.find(i => i.s?.id === id)||{}).id || ""}">${id}</a>` : id;
function prose(src) { let out = "", para = [], list = null, pre = null;
  const fp = () => { if (para.length) { out += `<p>${inline(para.join(" "))}</p>`; para = []; } }, fl = () => { if (list) { out += `<${list.k}>${list.i.map(x => `<li${x.v ? ` value="${x.v}"` : ""}>${inline(x.s)}</li>`).join("")}</${list.k}>`; list = null; } };
  for (const raw of String(src||"").split("\n")) { const l = raw.replace(/\s+$/,""); let m;
    if (/^\s*#\+begin/i.test(l)) { fp(); fl(); pre = []; continue; }
    if (/^\s*#\+end/i.test(l)) { if (pre) out += `<pre>${esc(pre.join("\n"))}</pre>`; pre = null; continue; }
    if (pre) { pre.push(l); continue; }
    if (!l.trim()) { fp(); fl(); continue; }
    if ((m = /^\s*(?:[-+]|(\d+)[.)])\s+(?:\[([ xX])\]\s+)?(.*)/.exec(l))) { fp(); const k = m[1] ? "ol" : "ul"; if (!list || list.k !== k) { fl(); list = {k, i:[]}; } list.i.push({v:m[1], s:m[3]}); continue; }
    if (list && /^\s+/.test(raw)) { list.i[list.i.length-1].s += " " + l.trim(); continue; }
    fl(); if ((m = /^\*+\s+(.*)/.exec(l)) || (m = /^([A-Z][^.]{2,50}):$/.exec(l))) { fp(); out += `<h3>${inline(m[1])}</h3>`; continue; }
    para.push(l.trim()); }
  fp(); fl(); if (pre) out += `<pre>${esc(pre.join("\n"))}</pre>`; return out; }
const FIND = /^- \[([ xX])\] \w+:\w+ (\w+) ([^:]+): (.*)$/;
function summary(i) { if (!i.sum) return `<p class="muted">Nobody has written a summary. The title is all there is.</p>`;
  if (!i.fu) return prose(i.sum);
  const rows = [], rest = []; i.sum.split("\n").forEach(l => { const m = FIND.exec(l); if (m) { const [h, ...t] = m[4].split(" \u2014 "); rows.push({sev:m[2], who:m[3], h, t:t.join(" \u2014 ")}); } else rest.push(l); });
  return rows.map(r => `<details class="find-row"><summary><span class="sev ${esc(r.sev)}">${esc(r.sev.replace("_"," "))}</span><span>${inline(r.h)}</span></summary><div>${inline(r.t)}<br>Found by ${esc(r.who.split("/")[0].replace(/_/g," "))}</div></details>`).join("") + prose(rest.join("\n")); }
function pool() { return I.filter(i => S.p === null || i.p === S.p); }
function hits(b) { const w = S.q.toLowerCase().split(/\s+/).filter(Boolean);
  return pool().filter(i => i.b === b && (!w.length || w.every(x => (i._h ??= [i.id, i.s?.id, i.title, i.sum, (i.oqs||[]).join(" "), (i.log||[]).join(" ")].join(" ").toLowerCase()).includes(x)))); }
function paintProjects() { const c = {}; I.forEach(i => { if (i.b === "open") c[i.p] = (c[i.p]||0) + 1; });
  const names = Object.keys(SLOT).filter(p => I.some(i => i.p === p)).sort((a,b) => (!a)-(!b) || a.localeCompare(b));
  $("projects").innerHTML = [[null,"All projects",I.filter(i=>i.b==="open").length], ...names.map(p => [p, pname(p), c[p]||0])].map(([p,n,k]) =>
    `<button data-p="${p === null ? "*" : esc(p)}" ${p !== null ? `style="--pc:var(--pj-${SLOT[p]})"` : ""} ${S.p === p ? 'aria-current="true"' : ""}>${esc(n)} <small>${k} open</small></button>`).join(""); }
let shown = [];
function paintList() { const per = Object.fromEntries(BUCKET.map(([b]) => [b, hits(b)]));
  $("tabs").innerHTML = BUCKET.map(([b,n]) => `<button data-b="${b}" aria-pressed="${S.b===b}">${n} <b>${per[b].length}</b></button>`).join("");
  const all = per[S.b], fu = all.filter(i => i.fu).length;
  $("sub").innerHTML = fu ? `<label><input type="checkbox" id="fu" ${S.fu?"checked":""}> Include ${fu} review follow-ups</label>` : "";
  shown = S.fu ? all : all.filter(i => !i.fu);
  const by = {}; shown.forEach(i => by[i.pill[0]] = (by[i.pill[0]]||0) + 1); const gs = Object.keys(GROUP).filter(g => by[g]);
  if (!by[S.g]) S.g = null;
  if (gs.length > 1) $("sub").insertAdjacentHTML("afterbegin", `<div class="gs" role="group" aria-label="State">${gs.map(g => `<button class="pill p-${g}" data-g="${g}" aria-pressed="${S.g===g}">${GROUP[g]} ${by[g]}</button>`).join("")}${S.g ? `<button class="more" data-g="">Show all</button>` : ""}</div>`);
  if (S.g) shown = shown.filter(i => i.pill[0] === S.g);
  if (S.b === "in-flight") { const o = Object.keys(GROUP); shown = shown.map((i,k) => [i,k]).sort((a,b) => o.indexOf(a[0].pill[0]) - o.indexOf(b[0].pill[0]) || a[1] - b[1]).map(x => x[0]); }
  $("rows").innerHTML = shown.slice(0, S.n).map(i => `<li><button data-id="${i.id}" ${S.id===i.id?'aria-current="true"':""}><span class="t">${esc(i.title)}</span><span class="m"><span class="mm">${pill(i)}${S.p===null?tag(i.p):""}<span>${esc(pair(i))}</span>${i.pr?`<span class="pr">Priority ${i.pr}</span>`:""}${i.oq?`<span class="q">${i.oq} open ${i.oq===1?"question":"questions"}</span>`:""}</span><span class="age" title="last changed">${age(i.u||i.c)}</span></span></button></li>`).join("")
    || `<li class="empty">${S.q ? `No ${BUCKET.find(b=>b[0]===S.b)[1].toLowerCase()} idea has “${esc(S.q)}”. The numbers above show where it matches.` : "No ideas here."}</li>`; }
function path(i) { const r = (i.q||[]), live = r[0] && !/merged|abandoned|handed-off/.test(r[0].st), hasSpec = !!i.s, built = i.b === "built", no = built ? "skipped" : "not yet";
  if (i.b === "dropped") return `<ul class="path"><li class="done"><b>Captured</b>${day(i.c)||"date unknown"}</li><li class="now"><b>Dropped</b>${day(i.u)}</li></ul>`;
  const st = [["Captured", day(i.c)||"date unknown", 1], ["Explored", i.x || i.st==="INCUBATE" || i.log?.length ? (i.log?.length ? i.log.length+(i.log.length===1?" log entry":" log entries") : "yes") : no, i.x || i.log?.length || i.st==="INCUBATE"],
    ["Spec", hasSpec ? (i.s.st==="missing" ? "being written" : i.s.st) : no, hasSpec && i.s.st!=="missing"], i.s?.kind === "epic" ? ["Parts", i.roll ? i.roll[0]+" of "+i.roll[1]+" built" : "none yet", i.roll && i.roll[0] === i.roll[1]] : ["Queue", r.length ? (live ? r[0].st.replace(/-/g," ") : r.length+(r.length===1?" run":" runs")) : no, r.length && !live], ["Built", built ? day(i.bt) : no, built]];
  let now = i.s?.kind === "epic" && !built ? (i.roll && i.roll[0] === i.roll[1] ? 4 : 3) : live ? 3 : hasSpec && !built ? 2 : -1;
  return `<ul class="path">${st.map(([n,t,d],k) => `<li class="${k===now?"now":d?"done":""}"><b>${n}</b>${esc(t)}</li>`).join("")}</ul>`; }
function link(id) { const x = known(id); if (!x) return `<li>${esc(id)} <span class="st">not found</span></li>`;
  return x.spec ? `<li><button class="link" data-ref="${id}"><span class="n">${esc(x.t)}</span><span class="st">${id}, ${esc(x.st)}</span></button></li>` : `<li><button class="link" data-ref="${id}"><span class="n">${esc(x.title)}</span><span class="st">${esc(pair(x))}, ${esc(word(x).toLowerCase())}</span></button></li>`; }
function acts(i) { const live = (i.q||[])[0] && !/merged|abandoned|handed-off/.test(i.q[0].st); let h = "";
  if (S.plan === "sent") h = `<span><b>Added to queue.</b> <span class="why">Mockup: nothing was sent.</span></span>`;
  else if (live) h = `<button class="go">Open its run</button>`;
  else if (i.b === "open" && !i.s) h = S.plan === "open" ? "" : `<button class="go" data-act="plan">Add to queue</button>`;
  else if (i.s) h = `<span class="why">${i.b==="built" ? "Already built as "+i.s.id+"." : i.s.kind==="epic" ? "This is an epic: its parts are queued, not the epic." : "It has a spec. Queue "+i.s.id+" from the roadmap."}</span>`;
  if (S.plan !== "open") h += `<button class="plain" data-act="copy">Copy link</button>`;
  else h = `<div class="preview"><p>Add ${i.id} to the queue?</p><ul><li>The queue writes the spec first, then builds it.</li><li>${esc(pname(i.p))}, lean profile, priority 3, cost cap $15.</li>${i.after.length?`<li>It waits for ${i.after.join(", ")}.</li>`:"<li>It waits for nothing. All 4 slots are busy, so it starts when one is free.</li>"}${i.sum?"":"<li><b>There is no summary, so the spec writer has only the title.</b></li>"}</ul><button class="go" data-act="send">Add to queue</button> <button class="plain" data-act="cancel">Cancel</button></div>`;
  return `<div class="acts">${h}</div>`; }
function side(i) { const s = [], sec = (t,b) => s.push(`<section><h3>${t}</h3>${b}</section>`);
  if (i.ep) { const e = known(i.ep), own = I.find(x => x.s?.id === i.ep); sec("Epic", `<ul>${own ? link(own.id) : link(i.ep)}</ul>${own?.roll?`<div class="roll"><i style="width:${100*own.roll[0]/own.roll[1]}%"></i></div><span class="st">${own.roll[0]} of ${own.roll[1]} built</span>`:""}`); }
  if (i.roll) { const kids = I.filter(x => x.ep === i.s.id && x !== i), bare = kids.filter(k => !k.s && k.b === "open").length; sec("Parts", `<div class="roll"><i style="width:${100*i.roll[0]/i.roll[1]}%"></i></div><span class="st">${i.roll[0]} of ${i.roll[1]} specs built${bare ? `, and ${bare} ${bare===1?"idea":"ideas"} with no spec yet` : ""}</span><ul>${kids.slice(0,8).map(k=>link(k.id)).join("")}</ul>${kids.length>8?`<span class="st">and ${kids.length-8} more</span>`:""}`); }
  if (i.after.length) sec("Waits for", `<ul>${i.after.map(link).join("")}</ul>`);
  const h = HOLDS.get(i.id)||[]; if (h.length) sec("Holds back", `<ul>${h.map(x=>link(x.id)).join("")}</ul>`);
  if (i.q) sec(i.q.length>1?"Queue runs":"Queue run", `<ul>${i.q.map(r=>`<li><button class="ref">${day(r.d)}</button> <span class="st">${esc(r.st.replace(/-/g," "))}</span></li>`).join("")}</ul>`);
  if (i.close?.length) sec("Closed", i.close.map(c=>`<p>${inline(c.replace(/^→ /,"").replace(/^close reason: /,""))}</p>`).join(""));
  if (i.next && i.b !== "built" && i.b !== "dropped") sec("Suggested next step", `<p><code>${esc(i.next)}</code></p>`);
  const f = [["Kind",i.k],["Priority",i.pr||"none"],["Tags",i.tags.filter(t=>t!==i.k).join(", ")||"none"],["Time logged",i.h?i.h+" h":"none"],["Last change",day(i.u)||"unknown"]];
  if (!i.ep && !i.roll) f.unshift(["Epic","none"]); if (!i.after.length) f.push(["Waits for","nothing"]);
  sec("Details", `<ul>${f.map(([k,v])=>`<li><span class="st">${k}</span> ${esc(v)}</li>`).join("")}</ul>`); return `<aside class="side">${s.join("")}</aside>`; }
function paintIdea(i) { const log = [...(i.log||[])].reverse(), oq = i.oqs||[], rq = i.rqs||[];
  $("reader").innerHTML = `<div class="bar"><button class="back" data-act="back" title="Escape does the same"><span aria-hidden="true">\u2190</span><span>Back to <span class="wide">recent changes</span><span class="slim">the list</span></span></button></div><div class="idea"><div class="names">${tag(i.p)}<b>${esc(pair(i))}</b>${pill(i)}</div><h1>${esc(i.title)}</h1>${path(i)}${acts(i)}<div class="cols"><div class="text">
  <section><h2>${i.fu?"Findings":"Summary"}</h2><div class="prose">${summary(i)}</div></section></div><div class="talk">
  <section><h2>Questions<span>${oq.length||rq.length?`${oq.length} open, ${rq.length} answered`:"none"}</span></h2>${oq.length||rq.length?`<ul class="qs">${oq.map(q=>`<li><span>${inline(q)}</span></li>`).join("")}${rq.map(q=>`<li class="ok"><span>${inline(q)}</span></li>`).join("")}</ul>`:""}</section>
  <section><h2>Log<span>${log.length?`${log.length} ${log.length===1?"entry":"entries"}, newest first`:"empty"}</span></h2>${log.length?`<ol class="log">${log.map(e=>{ const [h,...r]=e.split("\n"), m=/\[(\d{4}-\d\d-\d\d)[^\]]*?(\d\d:\d\d)?\]/.exec(h); return `<li><time>${m?day(m[1]+"T12:00")+(m[2]?", "+m[2]:""):esc(h)}</time><div class="prose body">${prose(m && h.replace(m[0],"").replace(/^[*\s]+/,"").trim() ? h.replace(m[0],"").replace(/^[*\s]+/,"")+"\n"+r.join("\n") : r.join("\n"))}</div></li>`; }).join("")}</ol>`:""}</section></div>${side(i)}</div></div>`;
  document.querySelectorAll(".log .body").forEach(b => { if (b.scrollHeight > 230) { b.classList.add("clip"); b.insertAdjacentHTML("afterend", `<button class="more" data-act="more">Show all of it</button>`); } }); }
function paintOver() { const max = Math.max(...D.score.filter(s=>s.p!=="*").flatMap(s=>[s.new,s.built]),1), acts = D.activity.filter(a => S.p===null || BY.get(a.id)?.p===S.p); let last = "";
  $("reader").innerHTML = `<div class="over"><h1>${S.p===null?"What changed lately":"What changed lately in "+esc(pname(S.p))}</h1><div class="cols"><div class="act">${acts.slice(0,40).map(a => { const i = BY.get(a.id), d = day(a.w), h = d!==last?`<h3>${d}</h3>`:""; last = d; return `${h}<button data-id="${a.id}"><time>${a.w.slice(11)==="00:00"?"":a.w.slice(11)}</time><span class="st">${a.k==="specced"?"got a spec":a.k}</span><span class="n">${esc(i.title)}</span><span class="st">${esc(pair(i))}</span></button>`; }).join("")||`<p class="muted">Nothing among the last 60 changes.</p>`}</div>
  <section><h2>Last 7 days</h2><div class="move">${D.score.filter(s=>s.p!=="*"&&(s.new||s.built)&&(S.p===null||s.p===S.p)).map(s=>`${tag(s.p)}<div class="bars"><span><i class="new" style="width:${70*s.new/max}%"></i>${s.new} new</span><span><i class="blt" style="width:${70*s.built/max}%"></i>${s.built} built</span></div>`).join("")||'<span class="muted">No new or built ideas.</span>'}</div></section></div></div>`; }
function paintReader() { const i = S.id && BY.get(S.id); document.body.classList.toggle("reading", !!i); i ? paintIdea(i) : paintOver(); }
function route() { const m = /^#\/ideas\/(IDEA-\d+)/.exec(location.hash), id = m && BY.has(m[1]) ? m[1] : null; if (id !== S.id) { S.plan = null; S.id = id; }
  if (id) { const i = BY.get(id); if (S.p !== null && i.p !== S.p) S.p = i.p; if (!shown.includes(i)) { S.g = null; S.b = i.b; if (i.fu) S.fu = true; if (S.q && !hits(S.b).includes(i)) { S.q = ""; $("find").value = ""; } } paintProjects(); paintList(); const k = shown.indexOf(i); if (k >= S.n) { S.n = k + 40; paintList(); } }
  else { paintProjects(); paintList(); }
  paintReader(); $("reader").scrollTop = 0; document.querySelector(".rows [aria-current]")?.scrollIntoView({block:"nearest"}); }
const open = id => { location.hash = id ? "#/ideas/" + id : "#/ideas"; };
const project = p => { S.p = p; S.n = 80; $("rows").scrollTop = 0; if (S.id && p !== null && BY.get(S.id).p !== p) return open(null); paintProjects(); paintList(); if (!S.id) paintOver(); };
document.addEventListener("click", e => { const t = e.target.closest("button, a.ref"); if (!t) return; if (t.tagName === "A") e.preventDefault(); const d = t.dataset;
  if ("p" in d) project(d.p === "*" ? null : d.p); else if ("g" in d) { S.g = d.g && d.g !== S.g ? d.g : null; S.n = 80; paintList(); $("rows").scrollTop = 0; }
  else if (d.b) { S.b = d.b; S.g = null; S.n = 80; paintList(); $("rows").scrollTop = 0; }
  else if (d.id) open(d.id); else if (d.ref) { const x = BY.get(d.ref) || I.find(i => i.s?.id === d.ref); hide(); if (x) open(x.id); }
  else if (d.act === "back") open(null); else if (d.act === "more") { t.previousElementSibling.classList.toggle("clip"); t.textContent = t.previousElementSibling.classList.contains("clip") ? "Show all of it" : "Show less"; }
  else if (d.act === "copy") { navigator.clipboard?.writeText(location.href); t.textContent = "Copied"; }
  else if (d.act) { S.plan = {plan:"open",send:"sent",cancel:null}[d.act]; const y = $("reader").scrollTop; paintIdea(BY.get(S.id)); $("reader").scrollTop = y; document.querySelector(".acts .go, .acts .plain")?.focus(); } });
document.addEventListener("change", e => { if (e.target.id === "fu") { S.fu = e.target.checked; paintList(); } if (e.target.id === "theme") { const v = e.target.value; v === "auto" ? delete document.documentElement.dataset.theme : document.documentElement.dataset.theme = v; } });
$("find").addEventListener("input", e => { S.q = e.target.value; S.n = 80; paintList(); });
$("rows").addEventListener("scroll", e => { const r = e.target; if (S.n < shown.length && r.scrollTop + r.clientHeight > r.scrollHeight - 400) { S.n += 80; paintList(); } });
const hide = () => { $("pop").hidden = true; };
function pop(e) { const t = e.target.closest?.("[data-ref]"); if (!t) return hide(); const x = known(t.dataset.ref); if (!x) return; const p = $("pop"), r = t.getBoundingClientRect();
  p.innerHTML = x.spec ? `${x.spec}<b>${esc(x.t)}</b><span class="muted">Spec, ${esc(x.st)}</span>` : `${tag(x.p)} ${esc(pair(x))}<b>${esc(x.title)}</b><span class="muted">${esc(word(x))}${x.oq?`, ${x.oq} open questions`:""}</span>`;
  p.hidden = false; p.style.left = Math.max(8, Math.min(r.left, innerWidth - p.offsetWidth - 12)) + "px"; p.style.top = (r.bottom + p.offsetHeight + 12 > innerHeight ? r.top - p.offsetHeight - 6 : r.bottom + 6) + "px"; }
document.addEventListener("mouseover", pop); document.addEventListener("focusin", pop); $("reader").addEventListener("scroll", hide);
document.addEventListener("keydown", e => { const inp = /INPUT|SELECT/.test(e.target.tagName); if (e.key === "Escape") { if (inp) e.target.blur(); else if (S.plan === "open") { S.plan = null; paintIdea(BY.get(S.id)); } else open(null); return; }
  if (inp || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "/") { e.preventDefault(); $("find").focus(); } if (e.key === "j" || e.key === "k") { const k = shown.findIndex(i => i.id === S.id), n = shown[Math.max(0, Math.min(shown.length-1, k + (e.key==="j"?1:-1)))]; if (n) open(n.id); }
  if (e.key === "[" || e.key === "]") { const b = [...$("projects").children], k = b.findIndex(x => x.hasAttribute("aria-current")); b[(k + (e.key==="]"?1:-1) + b.length) % b.length].click(); } });
addEventListener("hashchange", route); route();
