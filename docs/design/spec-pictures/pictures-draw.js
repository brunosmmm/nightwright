"use strict";
/* One look for every picture. Boxes are HTML on a grid, so text wraps and can be selected; arrows are drawn over it after measuring. */
const NSV = "http://www.w3.org/2000/svg", TYPE = {change:"Change to the design", map:"System map", data:"Data model", order:"Order of events", screen:"Screen"};
const partName = id => MAP.system.nodes.find(n => n.id === id).name;
/* a change shows only the marked parts and what they touch, each in its place on the map */
function near(b, m) { const keep = new Set(Object.keys(m)); b.links.forEach(([x,y]) => { if (m[x]) keep.add(y); if (m[y]) keep.add(x); }); return {nodes:b.nodes.filter(n => keep.has(n.id)), links:b.links.filter(([x,y]) => m[x] || m[y])}; }
function boxes(pic) { const m = pic.marks, b = pic.on ? near(MAP[pic.on], m) : pic.base || pic, cols = Math.max(...b.nodes.map(n => n.at[0])), rows = [...new Set(b.nodes.map(n => n.at[1]))].sort();
  const span = pic.half ? 2 : 1;
  return `<div class="g${m ? " chg" : ""}${pic.half ? " half" : ""}${pic.chain ? " chain" : ""}" style="--n:${pic.cols || cols}" data-links="${esc(JSON.stringify(b.links))}">${b.nodes.map(n => { const k = m && m[n.id], w = pic === MAP.system && WORK[n.id];
    const cls = ["bx", n.out && "out", n.store && "store", k && "mk mk-"+k[0], m && !k && "dim", pic.type === "data" && "ent"].filter(Boolean).join(" ");
    const inner = `<b>${esc(n.name)}${k ? ` <em>${k[0] === "new" ? "New" : k[0] === "changed" ? "Changed" : "Removed"}</em>` : ""}</b>${n.where ? `<i>${esc(n.where)}</i>` : ""}${k && k[1] ? `<span>${esc(k[1])}</span>` : n.say && !m ? `<span>${esc(n.say)}</span>` : ""}${n.f ? `<ul>${n.f.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}${n.mod && (k || !m) ? `<code>${esc(n.mod)}</code>` : ""}${w ? `<u>${w.length} in progress</u>` : ""}`;
    const at = `style="grid-column:${n.at[0]}${span > 1 ? "/span 2" : ""};grid-row:${rows.indexOf(n.at[1])+1}" data-n="${n.id}"`;
    return pic === MAP.system && !n.out ? `<button class="${cls}" ${at} data-part="${n.id}">${inner}</button>` : `<div class="${cls}" ${at}>${inner}</div>`; }).join("")}</div>`; }
function order(p) { const n = p.actors.length;
  return `<div class="ord" style="--n:${n}">${p.actors.map((a,i) => `<b style="grid-column:${i+1};grid-row:1">${esc(a)}</b><s style="grid-column:${i+1};grid-row:2/${p.steps.length+2}"></s>`).join("")}${p.steps.map((s,k) => { const row = k + 2;
    if (typeof s[0] === "string") return `<p class="nt ${s[0]}" style="grid-column:${s[1]+1};grid-row:${row}">${esc(s[2])}</p>`;
    const a = Math.min(s[0],s[1]), z = Math.max(s[0],s[1]), w = z - a; return `<p class="ar ${s[1] < s[0] ? "l" : "r"}${s[3] ? " hot" : ""}" style="grid-column:${a+1}/${z+2};grid-row:${row};--w:${w+1}"><span>${esc(s[2])}</span></p>`; }).join("")}</div>`; }
function body(p) { return p.type === "order" ? order(p) : p.type === "screen" ? `<img src="${SCREEN_IMG}" alt="The approved Ideas page">` : boxes(p); }
function figure(p, k) { const stamp = p.sketch ? "Sketch, before the spec" : p.built ? "As built" : "As planned";
  return `<figure class="pic"><figcaption><h2>${esc(p.title)}</h2><span class="muted">${TYPE[p.type]}. ${stamp}.</span>${p.on && MAP[p.on].type === "map" ? ` <button class="more" data-map="${p.on}">See it on the map</button>` : ""}</figcaption>${body(p)}</figure>`; }
/* the block in an open idea: one line for where it is, one picture, the second one closed */
function picturesOf(i) { const x = PICS[i.id]; if (!x || !x.pics.length) return "";
  const [a, b] = x.pics; return `<section class="pics">${a ? figure(a) : ""}${b ? `<details class="second"><summary>Also: ${esc(b.title)} <span class="muted">${TYPE[b.type]}</span></summary>${body(b)}</details>` : ""}</section>`; }
const where = i => PICS[i.id] ? `<p class="where">Part of <button class="ref" data-map="system" data-hi="${PICS[i.id].part[0]}">${esc(partName(PICS[i.id].part[0]))}</button></p>` : "";
/* the map view, in place of the reader */
function paintAgents() { const all = Object.entries(AGENT_PICS), yes = all.filter(([,v]) => v.pics.length), no = NO_PICTURE;
  const head = (id, spec) => { const i = BY.get(id), t = i ? i.title : D.specs[spec].t; return `<h2>${esc(t)}</h2><p class="muted">${i ? `<button class="ref" data-ref="${id}">${id} / ${spec}</button>` : `${spec}, no idea linked`}</p>`; };
  $("reader").innerHTML = `<div class="bar"><button class="back" data-act="unmap"><span aria-hidden="true">\u2190</span><span>Back to ${S.id ? esc(S.id) : "recent changes"}</span></button></div>
  <div class="mapv ags"><h1>Written by agents, drawn by the page</h1><p class="muted">Nothing here was corrected by hand. The line above each picture is what a separate agent found when it checked every fact against the spec and the code.</p>
  ${yes.map(([id, v]) => `<section>${head(id, v.agent)}${CHECKED[v.agent] ? `<p class="ck"><b>${esc(CHECKED[v.agent][0])}</b> ${esc(CHECKED[v.agent][1])}</p>` : ""}${v.pics.map(p => figure(p)).join("")}</section>`).join("")}
  <section><h2>No picture, by the agent's choice</h2><ul>${no.map(s => { const i = I.find(x => x.s?.id === s); return i ? link(i.id) : `<li>${esc(D.specs[s].t)} <span class="st">${s}, no idea linked</span></li>`; }).join("")}</ul></section></div>`; wires(); }
function paintMap() { if (S.map[0] === "agents") return paintAgents(); const [k, hi] = S.map, p = MAP[k], sel = k === "system" && hi, work = sel && WORK[sel] || [], done = sel ? Object.keys(PICS).filter(id => PICS[id].part[0] === sel && !work.includes(id)) : [];
  const n = sel && p.nodes.find(x => x.id === sel);
  $("reader").innerHTML = `<div class="bar"><button class="back" data-act="unmap"><span aria-hidden="true">\u2190</span><span>Back to ${S.id ? esc(S.id) : "recent changes"}</span></button></div>
  <div class="mapv"><div class="mt"><h1>${esc(p.title)}</h1><div class="tabs">${[["system","Parts"],["data","Stored data"]].map(([a,t]) => `<button data-map="${a}" aria-pressed="${a === k || a === "system" && k === "runs"}">${t}</button>`).join("")}</div></div>
  <p class="muted">${esc(p.say)}${k === "runs" ? ` <button class="more" data-map="system">Whole system</button>` : ""}</p><div class="pic">${boxes(p)}</div>
  ${n ? `<section class="pw"><h2>${esc(n.name)}</h2>${n.open ? `<button class="plain" data-map="${n.open}">Open this part</button>` : ""}<h3>In progress</h3>${work.length ? `<ul>${work.map(link).join("")}</ul>` : `<p class="muted">Nothing right now.</p>`}${done.length ? `<h3>Built lately</h3><ul>${done.map(link).join("")}</ul>` : ""}</section>` : ""}</div>`;
  if (n) document.querySelector(`.mapv [data-n="${sel}"]`).setAttribute("aria-current","true"); wires(); }
/* arrows: one lane for each source in the gap between two rows, so lines of one source share a trunk and lines of two never do */
function wires() { document.querySelectorAll(".g").forEach(g => { g.querySelector("svg")?.remove(); g.querySelectorAll(".lb").forEach(x => x.remove()); if (!g.offsetWidth) return;
  const R = g.getBoundingClientRect(), box = id => { const r = g.querySelector(`[data-n="${id}"]`).getBoundingClientRect(); const e = g.querySelector(`[data-n="${id}"]`).style; return {x:r.left-R.left, y:r.top-R.top, w:r.width, h:r.height, c:+e.gridColumn.split("/")[0], r:+e.gridRow.split("/")[0]}; };
  const L = JSON.parse(g.dataset.links), B = {}, all = [...g.querySelectorAll("[data-n]")].map(e => (B[e.dataset.n] = box(e.dataset.n), e.dataset.n)), rowTop = r => Math.min(...all.filter(i => B[i].r === r).map(i => B[i].y)), rowBot = r => Math.max(...all.filter(i => B[i].r === r).map(i => B[i].y + B[i].h));
  const down = L.filter(([a,b]) => B[b].r > B[a].r), inP = (b) => down.filter(l => l[1] === b), touched = id => g.querySelector(`[data-n="${id}"]`).classList.contains("mk"), marked = !!g.querySelector(".mk");
  const s = document.createElementNS(NSV,"svg"); s.setAttribute("width",R.width); s.setAttribute("height",R.height); s.setAttribute("aria-hidden","true");
  const put = (d, hot) => { const p = document.createElementNS(NSV,"path"); p.setAttribute("d",d); p.setAttribute("class", marked && !hot ? "w dimw" : "w"); s.append(p); };
  const tip = (x,y,dx,dy,hot) => { const p = document.createElementNS(NSV,"path"), q = dx ? `M${x} ${y}l${-7*dx} -4v8z` : `M${x} ${y}l-4 ${-7*dy}h8z`; p.setAttribute("d",q); p.setAttribute("class", marked && !hot ? "tp dimw" : "tp"); s.append(p); };
  const lab = (t,x,y,cls) => { if (!t) return; const e = document.createElement("span"); e.className = "lb " + cls; e.textContent = t; e.style.left = x+"px"; e.style.top = y+"px"; g.append(e); };
  /* an arrow that passes other rows runs in the gap between two columns; each has its own lane */
  let lanes = 0;
  const free = (x, y1, y2) => all.every(i => B[i].x > x+6 || B[i].x+B[i].w < x-6 || B[i].y > y2-4 || B[i].y+B[i].h < y1+4);
  const long = (a, b, t, hot) => { const up = B[b].r < B[a].r, P = up ? B[b] : B[a], Q = up ? B[a] : B[b], same = P.r === Q.r, off = 9*(lanes++ % 3);
    const x1 = P.x + P.w*.8, x2 = Q.x + Q.w*.82;
    if (same) { const y = rowBot(P.r) + 12 + off; put(`M${x1} ${P.y+P.h+(up?5:0)}V${y}H${x2}V${Q.y+Q.h+5}`,hot); tip(x2,Q.y+Q.h,0,-1,hot); lab(t,(x1+x2)/2,y-2,"hz"+(hot||!marked?"":" dimw")); return; }
    const y1 = rowBot(P.r) + 9 + off, y2 = rowTop(Q.r) - 20 - off, want = (x1+x2)/2, xs = []; for (let x = 4; x < R.width-4; x += 4) if (free(x,y1,y2)) xs.push(x);
    xs.push(R.width + 10); const x = xs.sort((p,q) => Math.abs(p-want) - Math.abs(q-want))[0] + off/2;
    put(`M${x1} ${P.y+P.h+(up?5:0)}V${y1}H${x}V${y2}H${x2}V${Q.y-(up?0:5)}`,hot); up ? tip(x1,P.y+P.h,0,-1,hot) : tip(x2,Q.y,0,1,hot); lab(t,x,(y1+y2)/2,"vt"+(hot||!marked?"":" dimw")); };
  L.forEach(([a,b,t]) => { const A = B[a], C = B[b], hot = touched(a) || touched(b);
    if (g.classList.contains("half") && (Math.abs(C.r - A.r) > 1 || C.r < A.r || A.r === C.r && Math.abs(A.c - C.c) > 2)) { long(a,b,t,hot); return; }
    if (A.r === C.r) { const d = C.c > A.c ? 1 : -1, y = Math.min(A.y+A.h, C.y+C.h, Math.max(A.y, C.y) + 34) - 6, x1 = d > 0 ? A.x+A.w : A.x, x2 = d > 0 ? C.x : C.x+C.w; put(`M${x1} ${y}H${x2-d*5}`,hot); tip(x2,y,d,0,hot); lab(t,(x1+x2)/2,y-3,"hz"+(hot||!marked?"":" dimw")); return; }
    const ins = inP(b).sort((p,q) => B[p[0]].x - B[q[0]].x), k = ins.findIndex(l => l[0] === a), x2 = C.x + C.w*(k+1)/(ins.length+1);
    if (C.r - A.r > 1) { const y = A.y + A.h/2; put(`M${A.x+A.w} ${y}H${x2}V${C.y-5}`,hot); tip(x2,C.y,0,1,hot); lab(t,x2,(rowTop(C.r-1)+rowBot(C.r-1))/2 - 60,"vt"+(hot||!marked?"":" dimw")); return; }
    const src = [...new Set(down.filter(l => B[l[0]].r === A.r && B[l[1]].r === A.r+1).map(l => l[0]))].sort((p,q) => B[p].x-B[q].x), top = rowBot(A.r), bot = rowTop(C.r), lane = top + (bot-top)*.32*(src.indexOf(a)+1)/src.length, x1 = Math.abs(A.x+A.w/2-x2) < 3 ? x2 : A.x + A.w/2;
    put(`M${x1} ${A.y+A.h}V${lane}H${x2}V${C.y-5}`,hot); tip(x2,C.y,0,1,hot); lab(t,x2,bot-8,"vt"+(hot||!marked?"":" dimw")); });
  g.prepend(s);
  /* a label that hits a box or another label moves: other side of its line, then higher */
  const put_ = [], hit = r => put_.some(q => r.left < q.right && q.left < r.right && r.top < q.bottom && q.top < r.bottom), pads = all.map(i => g.querySelector(`[data-n="${i}"]`).getBoundingClientRect());
  g.querySelectorAll(".lb").forEach(e => { const y = parseFloat(e.style.top), w = e.offsetWidth, x = parseFloat(e.style.left), v = e.classList.contains("vt");
    const tries = [[0,0],...(v ? [[-w-12,0],[0,-15],[-w-12,-15],[0,-30],[-w-12,-30],[0,28],[-w-12,28]] : [[0,-14],[0,17]])];
    for (const [dx,dy] of tries) { e.style.left = x+dx+"px"; e.style.top = y+dy+"px"; const r = e.getBoundingClientRect(); if (!hit(r) && !pads.some(q => r.left < q.right && q.left < r.right && r.top < q.bottom && q.top < r.bottom) && r.left >= R.left - 2) { put_.push(r); return; } }
    e.style.left = x+"px"; e.style.top = y+"px"; put_.push(e.getBoundingClientRect()); }); }); }
addEventListener("resize", () => wires()); document.addEventListener("toggle", () => wires(), true);
